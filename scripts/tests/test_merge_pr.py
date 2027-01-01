"""The receipt reader's gate verbs and the checks beside them, with what scripts/merge-pr.sh still does itself.

merge-pr.sh calls the review-gate entry and no longer runs the reader, so a case
about what `review_receipts.py` (merge, recheck, unrelated, store, compare,
reviewed-head), merge_pr_runs.py, base_in_head.py or merge_pr_decisions.py
decides runs that program once. A test name that says a head "merges" means the
program accepts it. The shell's own behaviour (arguments, refusal log, temp
files, item closes) runs the shell beside a stub entry.
"""

from __future__ import annotations

import atexit
import builtins
import contextlib
import datetime
import errno
import hashlib
import importlib.util
import json
import io
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
import uuid

import pytest

import receipt_rig
from merge_pr_gate_stub import STUB_ENTRY


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(os.environ.get("MERGE_PR_UNDER_TEST", ROOT / "scripts" / "merge-pr.sh"))
URL = "https://github.com/example/repo/pull/7"
# The repository URL names, as the review runner records it in each
# receipt's pr_repo: the URL's owner/repo, case-folded.
URL_REPO = "example/repo"

# The default pull request head is a real commit: the direct path's run check
# fetches it by exact OID and reads its workflow files. It is built the same
# way every time (fixed names, dates and contents), so its id is the same in
# every process, in a repository the git stub serves for the URL's repository
# (MERGE_TEST_REPOSITORY, unless a test names its own). Its one workflow is
# push-only, so the pull request's paths select none and the check needs one
# bound, green post-READY run.
DEFAULT_HEAD_WORKFLOW = (
    "name: Fixture\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
    "    steps: [{run: 'true'}]\n"
)
FIXED_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_AUTHOR_DATE": "2026-10-25T09:00:00+00:00",
    "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_DATE": "2026-10-25T09:00:00+00:00",
}


def fixed_head_repository(repo: Path, files: dict, branch: str | None = None) -> str:
    """A one-commit repository at `repo` holding `files`, committed with fixed identity and dates.

    With `branch`, `repo` exists already and the commit is a new root on that branch.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(FIXED_GIT_ENV, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")

    def run(*args):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
            env=env, check=True, capture_output=True, text=True,
        ).stdout.strip()

    if branch is None:
        repo.mkdir(parents=True)
        run("init", "-q", "-b", "main")
    else:
        run("switch", "-q", "--orphan", branch)
    for relative, text in files.items():
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        (repo / relative).write_text(text)
    run("add", "-A")
    run("commit", "-q", "-m", "fixture head")
    return run("rev-parse", "HEAD")


def _default_head():
    root = Path(tempfile.mkdtemp(prefix="merge-pr-default-head-"))
    atexit.register(shutil.rmtree, root, True)
    repo = root / "origin"
    sha = fixed_head_repository(
        repo, {".github/workflows/fixture.yml": DEFAULT_HEAD_WORKFLOW, "notes.md": "notes\n"}
    )
    return repo, sha


DEFAULT_ORIGIN, SHA = _default_head()
# A second head in the same repository, on its own root: a pull request merged
# at another head than SHA still has a commit the run check can fetch.
OTHER = fixed_head_repository(
    DEFAULT_ORIGIN, {".github/workflows/fixture.yml": DEFAULT_HEAD_WORKFLOW, "notes.md": "other\n"},
    branch="other",
)
OPUS = "claude-opus-5-6"
SONNET = "claude-sonnet-5-6"
SOL = "gpt-6.1-sol"
CODEX = "gpt-6.1-sol"
# The sol lane's pin (review_receipts.MODELS). Previous pins and sunset below
# are restated for monkeypatched RETIRED_MODELS transition tests; they are not
# the live table. The runner writes the pin as a sol receipt's requested_model.
SOL_PIN = "openai-codex/gpt-6.1-sol"
SOL_PREVIOUS = "openai-codex/gpt-5.6-sol"
SOL_SUNSET_TEXT = "2026-11-20T00:00:00Z"
SOL_SUNSET = datetime.datetime(2026, 11, 20, tzinfo=datetime.timezone.utc)
# The codex lane's previous pin, as bare as its pin CODEX: the codex lane
# passes no provider prefix. Its sunset is the sol lane's. Transition tests
# monkeypatch these onto RETIRED_MODELS.
CODEX_PREVIOUS = "gpt-6-sol"
TRANSITION_RETIRED = {
    "sol": (SOL_PREVIOUS, SOL_SUNSET_TEXT),
    "codex": (CODEX_PREVIOUS, SOL_SUNSET_TEXT),
}
WAIVER_BODY = "Summary\nWaiver: scripts/merge-pr.sh:12 — the path is unreachable because no caller passes it\n"

_BATCH_SPEC = importlib.util.spec_from_file_location(
    "single_family_docs_batch_for_merge_test",
    ROOT / "skills" / "session-handoff" / "single_family_docs_batch.py",
)
assert _BATCH_SPEC is not None and _BATCH_SPEC.loader is not None
batch_receipt = importlib.util.module_from_spec(_BATCH_SPEC)
_BATCH_SPEC.loader.exec_module(batch_receipt)

GH_STUB = r"""#!/usr/bin/env python3
import json, os, re, sys, urllib.parse
from pathlib import Path

root = Path(os.environ["MERGE_TEST_DIR"])
args = sys.argv[1:]
with (root / "gh.log").open("a") as handle:
    handle.write(json.dumps(args) + "\n")


def events():
    path = root / "events.log"
    return path.read_text().split() if path.exists() else []


def event(kind):
    with (root / "events.log").open("a") as handle:
        handle.write(kind + "\n")


def status(call, fail_call, status_name):
    named = os.environ.get(fail_call)
    if named is None or int(named) == call:
        return int(os.environ.get(status_name, "0"))
    return 0


if args[:1] == ["api"] and any("/timeline?" in arg for arg in args):
    events = [] if os.environ.get("GH_NO_READY") == "1" else [
        {"event": "ready_for_review", "created_at": "2026-10-25T10:00:00Z"}
    ]
    if os.environ.get("GH_TIMELINE_EVENTS") is not None:
        # A test's own timeline events, served as they are written.
        events = json.loads(os.environ["GH_TIMELINE_EVENTS"])
    if os.environ.get("GH_CONVERTED") == "1":
        events.insert(0, {"event": "convert_to_draft", "created_at": "2026-10-25T09:30:00Z"})
    # A draft flip that lands just before pull record read number
    # GH_LATE_FLIP_AFTER_PULL: every timeline read after that record read
    # carries its events (GH_LATE_FLIP is "convert" or "convert,ready").
    pull_calls = [
        line for line in (root / "gh.log").read_text().splitlines()
        if re.fullmatch(r'\["api", "repos/[^/]+/[^/]+/pulls/[0-9]+"\]', line)
    ]
    after = int(os.environ.get("GH_LATE_FLIP_AFTER_PULL", "1"))
    if os.environ.get("GH_LATE_FLIP") and len(pull_calls) >= after:
        times = {"convert": "2026-10-25T10:02:00Z", "ready": "2026-10-25T10:03:00Z"}
        names = {"convert": "convert_to_draft", "ready": "ready_for_review"}
        for kind in os.environ["GH_LATE_FLIP"].split(","):
            events.append({"event": names[kind], "created_at": times[kind]})
    print(json.dumps([events]))
    raise SystemExit(int(os.environ.get("GH_TIMELINE_STATUS", "0")))
if len(args) == 2 and args[0] == "api" and re.fullmatch(r"repos/[^/]+/[^/]+/pulls/[0-9]+", args[1]):
    # The pull request's own record: its creation time and current draft flag.
    if os.environ.get("GH_PULL_JSON") is not None:
        print(os.environ["GH_PULL_JSON"])
    else:
        print(json.dumps({
            "number": 7,
            "draft": os.environ.get("GH_PULL_DRAFT") == "1",
            "created_at": os.environ.get("GH_PULL_CREATED_AT", "2026-10-25T09:00:00Z"),
        }))
    raise SystemExit(int(os.environ.get("GH_PULL_STATUS", "0")))
def slug_of(endpoint):
    # owner/name of a repos/<owner>/<name>/... endpoint.
    match = re.match(r"repos/([^/]+)/([^/?]+)", endpoint)
    return "%s/%s" % match.groups() if match else "example/repo"


def endpoint_of():
    return next((arg for arg in args if arg.startswith("repos/")), "")


def pull_number():
    # The pull request the last GraphQL read named.
    for line in reversed((root / "gh.log").read_text().splitlines()):
        for arg in json.loads(line):
            if arg.startswith("number="):
                return int(arg.split("=", 1)[1])
    return 7


def head_branch():
    # The head branch the identity read serves.
    served = root / "identity.json"
    if served.exists():
        try:
            return json.loads(served.read_text())["data"]["repository"]["pullRequest"]["headRefName"]
        except (ValueError, KeyError, TypeError):
            pass
    return "roll/fixture"


def bound(run):
    # A run's trigger-side fields: a pull_request run of this pull request's head, by default.
    run.update({
        "name": os.environ.get("GH_RUN_NAME", "Fixture"),
        "event": os.environ.get("GH_RUN_EVENT", "pull_request"),
        "head_branch": os.environ.get("GH_RUN_BRANCH", head_branch()),
        "head_repository": {"full_name": os.environ.get("GH_RUN_HEAD_REPO", slug_of(endpoint_of()))},
        "repository": {"full_name": os.environ.get("GH_RUN_REPO", slug_of(endpoint_of()))},
    })
    return run


if args[:1] == ["api"] and any("/actions/runs?" in arg for arg in args):
    pull = json.loads((root / "state.json").read_text())["data"]["repository"]["pullRequest"]
    if (root / "runs.json").exists():
        # A test's own run list, every run as it is written.
        print(json.dumps([{"workflow_runs": json.loads((root / "runs.json").read_text())}]))
        raise SystemExit(0)
    runs = [] if os.environ.get("GH_NO_RUNS") == "1" else [bound({
        "id": 101,
        "head_sha": os.environ.get("GH_RUN_HEAD", pull["headRefOid"]),
        "created_at": os.environ.get("GH_RUN_CREATED_AT", "2026-10-25T10:01:00Z"),
        "status": "completed",
        "conclusion": "success",
    })]
    if runs and os.environ.get("GH_RUN_PATH") is not None:
        runs[0]["path"] = os.environ["GH_RUN_PATH"]
    if os.environ.get("GH_TWO_RUNS") == "1":
        runs.append(bound({
            "id": 102,
            "head_sha": pull["headRefOid"],
            "created_at": "2026-10-25T10:02:00Z",
            "status": "completed",
            "conclusion": "failure",
        }))
    print(json.dumps([{"workflow_runs": runs}]))
    if os.environ.get("GH_RUNS_STDERR") is not None:
        sys.stderr.write(os.environ["GH_RUNS_STDERR"])
    raise SystemExit(int(os.environ.get("GH_RUNS_STATUS", "0")))
if args[:1] == ["api"] and any(re.match(r"repos/[^/]+/[^/]+/pulls\?", arg) for arg in args):
    # The head-branch uniqueness read: the pull requests GitHub lists for the
    # query's (decoded) head value, this one and any of pulls.json's.
    endpoint = next(arg for arg in args if re.match(r"repos/[^/]+/[^/]+/pulls\?", arg))
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(endpoint).query, keep_blank_values=True)
    head = query.get("head", [""])[0]
    slug = slug_of(endpoint)
    owner = slug.split("/")[0]
    number = pull_number()
    listed = []
    if head == owner + ":" + head_branch() and os.environ.get("GH_PULLS_NO_SELF") != "1":
        listed.append({"number": number, "state": "open", "closed_at": None,
                       "head": {"ref": head_branch(), "repo": {"full_name": slug}}})
    siblings = root / "pulls.json"
    for sibling in json.loads(siblings.read_text()) if siblings.exists() else []:
        if owner + ":" + sibling["head"]["ref"] == head:
            listed.append(sibling)
    print(json.dumps([listed]))
    raise SystemExit(int(os.environ.get("GH_PULLS_STATUS", "0")))
if args[:1] == ["api"] and any(re.search(r"/actions/runs/[0-9]+/jobs\?", arg) for arg in args):
    # A run's own job list, when a test wrote jobs-<run id>.json.
    run_jobs = root / ("jobs-%s.json" % re.search(r"/actions/runs/([0-9]+)/jobs\?", endpoint_of()).group(1))
    if run_jobs.exists():
        print(json.dumps([{"jobs": json.loads(run_jobs.read_text())}]))
        raise SystemExit(0)
    if os.environ.get("GH_JOBS_JSON") is not None:
        print(json.dumps([{"jobs": json.loads(os.environ["GH_JOBS_JSON"])}]))
        raise SystemExit(0)
    conclusion = os.environ.get("CI_JOB_CONCLUSION", "success")
    jobs = [] if os.environ.get("GH_NO_JOBS") == "1" else [
        {"id": 201, "name": "test", "conclusion": conclusion}
    ]
    if os.environ.get("GH_TWO_JOBS") == "1":
        other = os.environ.get("GH_OTHER_JOB_CONCLUSION", "skipped")
        jobs.append({"id": 202, "name": "other", "conclusion": None if other == "null" else other})
    print(json.dumps([{"jobs": jobs}]))
    raise SystemExit(int(os.environ.get("GH_JOBS_STATUS", "0")))
if args[:2] == ["api", "graphql"] and any("mergeCommit" in arg for arg in args):
    # The reviewed-head reader's one read: GitHub's state, head and merge
    # commit. The squash commit's message is GitHub's default subject, then
    # the merge call's --body (merge-body), or a test's own merge-message.
    pull = json.loads((root / "state.json").read_text())["data"]["repository"]["pullRequest"]
    merged = (root / "merged").exists()
    commit = None
    if merged:
        if (root / "merge-message").exists():
            message = (root / "merge-message").read_text()
        elif (root / "merge-body").exists():
            message = "t (#7)\n\n" + (root / "merge-body").read_text()
        else:
            message = "t (#7)\n\n* fixture commit\n"
        commit = {"oid": "d" * 40, "message": message}
    print(json.dumps({"data": {"repository": {"pullRequest": {
        "state": "MERGED" if merged else pull["state"], "headRefOid": pull["headRefOid"], "mergeCommit": commit,
    }}}}))
    raise SystemExit(0)
if args[:2] == ["api", "graphql"] and any("headRefName labels" in arg for arg in args):
    # The identity read (PR_IDENTITY_QUERY): identity.json, or a pull
    # request's ordinary branch with no labels, in this repository, at the
    # served head. A read after the first serves identity2.json when it exists.
    with (root / "identity-reads.log").open("a") as handle:
        handle.write("read\n")
    reads = len((root / "identity-reads.log").read_text().split())
    served = root / "identity.json"
    if reads > 1 and (root / "identity2.json").exists():
        served = root / "identity2.json"
    if served.exists():
        sys.stdout.buffer.write(served.read_bytes())
    else:
        pull = json.loads((root / "state.json").read_text())["data"]["repository"]["pullRequest"]
        fields = dict(arg.split("=", 1) for arg in args if "=" in arg and not arg.startswith("query="))
        print(json.dumps({"data": {"repository": {"pullRequest": {
            "headRefName": "roll/fixture", "labels": {"totalCount": 0, "nodes": []},
            "headRepository": {"nameWithOwner": "%s/%s" % (fields.get("owner"), fields.get("name"))},
            "headRefOid": pull["headRefOid"],
        }}}}))
    # identity2.status: the exit status of every read after the first.
    if reads > 1 and (root / "identity2.status").exists():
        raise SystemExit(int((root / "identity2.status").read_text()))
    raise SystemExit(int(os.environ.get("GH_IDENTITY_STATUS", "0")))
if args[:2] == ["api", "graphql"]:
    call = events().count("graphql") + 1
    # The race is after the second file list: a read made before it is served
    # the state before the race.
    late = events().count("files") >= 2
    event("graphql")
    served = root / ("state2.json" if late and (root / "state2.json").exists() else "state.json")
    sys.stdout.buffer.write(served.read_bytes())
    raise SystemExit(status(call, "GH_GRAPHQL_FAIL_CALL", "GH_GRAPHQL_STATUS"))
if len(args) == 2 and args[0] == "api" and re.fullmatch(r"repos/[^/]+/[^/]+/compare/.+\.\.\.[0-9a-f]{40}", args[1]):
    # The base check: the base branch's tip against the head. By default the
    # tip is in the head.
    event("base")
    served = root / "base-compare.json"
    if served.exists():
        sys.stdout.buffer.write(served.read_bytes())
    else:
        print(json.dumps({"status": "ahead", "ahead_by": 1, "behind_by": 0, "total_commits": 1,
                          "base_commit": {"sha": "c" * 40}, "files": [], "commits": []}))
    code = int(os.environ.get("GH_BASE_STATUS", "0"))
    if code:
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
    raise SystemExit(code)
if args[:1] == ["api"]:
    call = events().count("files") + 1
    event("files")
    # Which temp file the caller pointed stdout at, by identity.
    tmpdir = os.environ.get("TMPDIR")
    if tmpdir and Path(tmpdir).is_dir():
        out = os.fstat(1)
        for entry in sorted(Path(tmpdir).iterdir()):
            if entry.is_file() and not entry.is_symlink():
                seen = entry.stat()
                if (seen.st_dev, seen.st_ino) == (out.st_dev, out.st_ino):
                    with (root / "tmpfiles.log").open("a") as handle:
                        handle.write(json.dumps({"call": call, "path": str(entry)}) + "\n")
    # A receipt that enters the store after the first check and before the recheck.
    race = root / "race-store"
    if call == 2 and race.is_dir():
        store = Path((race / "store").read_text())
        target = store / (race / "target").read_text()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((race / "receipt.json").read_bytes())
        with (store / "review-run.index").open("a") as handle:
            handle.write((race / "index-line").read_text())
    listed = root / ("files2.json" if call == 2 and (root / "files2.json").exists() else "files.json")
    pairs = json.loads(listed.read_text())
    compare = re.fullmatch(r"repos/[^/]+/[^/]+/compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})", args[-1])
    if compare is not None:
        # GitHub compares only the served base and head commits, and lists at
        # most 300 files of a comparison.
        pull = json.loads((root / "state.json").read_text())["data"]["repository"]["pullRequest"]
        if compare.groups() != (pull.get("baseRefOid"), pull.get("headRefOid")):
            print("gh: Not Found (HTTP 404)", file=sys.stderr)
            raise SystemExit(1)
        listed = pairs[:300]
    else:
        # The pull request's own files: GitHub's first page holds 30.
        listed = pairs if "--paginate" in args else pairs[:30]
    for pair in listed:
        print(json.dumps(pair))
    raise SystemExit(status(call, "GH_FILES_FAIL_CALL", "GH_FILES_STATUS"))
if args[:2] == ["pr", "view"] and "headRefOid,baseRefOid,changedFiles" in args:
    # The review runner's head-bound read, from the served state.
    pull = json.loads((root / "state.json").read_text())["data"]["repository"]["pullRequest"]
    print(json.dumps({key: pull[key] for key in ("headRefOid", "baseRefOid", "changedFiles")}))
    raise SystemExit(0)
if args[:2] == ["pr", "view"]:
    event("state")
    if os.environ.get("GH_VIEW_FAIL") == "1":
        print("gh: HTTP 502", file=sys.stderr)
        raise SystemExit(1)
    merged = (root / "merged").exists()
    print(json.dumps({"state": "MERGED" if merged else os.environ.get("PR_STATE_AFTER", "OPEN")}))
    raise SystemExit(0)
if args[:2] == ["pr", "merge"]:
    event("merge")
    # MERGE_HOLD=<path>: say the call is in flight, then hold until <path>.release.
    hold = os.environ.get("MERGE_HOLD")
    if hold:
        import time
        Path(hold).write_text("1")
        deadline = time.monotonic() + 60
        while not Path(hold + ".release").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
    # What the one-family intent log held when GitHub was asked to merge.
    intent = root / "single-family-docs-merges.log"
    if intent.is_file():
        (root / "log-at-merge").write_bytes(intent.read_bytes())
    # What the delta-carry log held when GitHub was asked to merge.
    carry = root / "carry-delta-merges.log"
    if carry.is_file():
        (root / "carry-log-at-merge").write_bytes(carry.read_bytes())
    # What the Sol refusal pair's intent log held when GitHub was asked to merge.
    sol_refused = root / "sol-refused-merges.log"
    if sol_refused.is_file():
        (root / "sol-log-at-merge").write_bytes(sol_refused.read_bytes())
    # The squash body the call set, and the reviewed-head log as it stood.
    if "--body" in args:
        (root / "merge-body").write_text(args[args.index("--body") + 1])
    reviewed = root / "receipts" / "reviewed-heads.log"
    (root / "reviewed-log-at-merge").write_bytes(reviewed.read_bytes() if reviewed.is_file() else b"")
    status = int(os.environ.get("MERGE_STATUS", "0"))
    if status == 0:
        (root / "merged").write_text("1")
    else:
        print("head commit did not match", file=sys.stderr)
    raise SystemExit(status)
raise SystemExit(97)
"""

GIT_STUB = r"""#!/usr/bin/env python3
import json, os, re, sys
from pathlib import Path

root = Path(os.environ["MERGE_TEST_DIR"])
args = sys.argv[1:]
if "fetch" in args:
    with (root / "git-fetch.log").open("a") as handle:
        handle.write(json.dumps(args) + "\n")
repository = os.environ.get("MERGE_TEST_REPOSITORY")
served = os.environ.get("MERGE_TEST_URL_GIT")


def mapped(arg):
    # The URL a test names, or by default any github.com repository URL: no
    # fetch ever leaves the machine.
    if served is not None:
        return arg == served
    return re.fullmatch(r"https://github\.com/[^/]+/[^/]+\.git", arg) is not None


if repository is not None:
    args = [repository if mapped(arg) else arg for arg in args]
real = os.environ["MERGE_TEST_REAL_GIT"]
os.execv(real, [real, *args])
"""


# Condition (a)'s refusal when no first-parent head offers any approval.
APPROVED_HEAD_MISSING = (
    "unrelated_update_refused: a approved_head_missing: no first-parent head has both "
    "claude and gpt receipts, nor a single-family docs approval"
)


def digest(paths) -> str:
    """The changed-files digest, computed here independently of the reader."""
    return hashlib.sha256(b"".join(p.encode("utf-8") + b"\0" for p in sorted(set(paths)))).hexdigest()


# What each tier asks of a lane (review_receipts.TIERS), restated here so the
# tests do not read the table they check.
TIER_WORDS = {
    "docs": {"claude": ("claude-sonnet-5-6", "medium"), "sol": "low", "codex": "low"},
    "code": {"claude": ("claude-sonnet-5-6", "high"), "sol": "high", "codex": "high"},
    "guard": {"claude": ("claude-opus-5-6", "high"), "sol": "xhigh", "codex": "high"},
}
DEFAULT_FILES = [["notes.md", None]]


def tiered(lane, model, tier, /, files=None, **fields):
    """A receipt the tiered runner writes: its tier, words and the files digest."""
    doc = receipt(lane, model)
    paths = []
    for new, old in files or DEFAULT_FILES:
        paths += [old, new] if old else [new]
    doc.update({
        "tier": tier,
        "class_claimed": tier,
        "class_from_diff": tier,
        "class_culprits": [],
        "changed_files_sha256": digest(paths),
        "requested_model": SOL_PIN if lane == "sol" else model,
        "requested_effort": TIER_WORDS[tier]["claude"][1] if lane == "claude-empirical" else None,
        "requested_thinking": None if lane == "claude-empirical" else TIER_WORDS[tier][lane],
    })
    for key, value in fields.items():
        if value is DROP:
            doc.pop(key, None)
        else:
            doc[key] = value
    return doc


DROP = object()


def receipt(lane, model, head=SHA, bugs=0, verdict="approved", pr=7):
    return {
        "lane": lane,
        "served_model": model,
        "pr": pr,
        "pr_repo": URL_REPO,
        "reviewed_head": head,
        "round": 1,
        "verdict": verdict,
        "open_bugs": bugs,
        "result_path": "/dev/null",
    }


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


def state_document(default="main", head=SHA, base="main", base_oid="c" * 40, state="OPEN",
                   draft=False, body="ok", changed=1) -> dict:
    """A PR_STATE_QUERY response."""
    return {"data": {"repository": {
        "defaultBranchRef": {"name": default},
        "pullRequest": {
            "headRefOid": head, "baseRefName": base, "baseRefOid": base_oid, "state": state,
            "isDraft": draft, "body": body, "changedFiles": changed,
        },
    }}}


class Rig:
    def __init__(self, tmp: Path):
        self.dir = tmp
        # A copy of merge-pr.sh and its reader, whose temp roots are only <tmp>/lane-tmp.
        self.script = receipt_rig.make(tmp, SCRIPT.parent) / "merge-pr.sh"
        receipt_rig.env(tmp)
        self.store = new_store(tmp / "receipts")
        bindir = tmp / "bin"
        bindir.mkdir()
        gh = bindir / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        git = bindir / "git"
        git.write_text(GIT_STUB)
        git.chmod(0o755)
        self.bindir = bindir
        # Every run's TMPDIR, so the temp files merge-pr.sh makes can be seen.
        self.tmp = tmp / "tmp"
        self.tmp.mkdir()
        self.files = DEFAULT_FILES
        self.pr = {}
        self.set_files(DEFAULT_FILES)
        self.set_pr()
        # What every run passes after --receipts: `extra_args`, then `--items <items>` when set.
        self.extra_args = []
        self.items = None

    def state(self) -> dict:
        fields = dict(self.pr)
        if fields.get("changed") is None:
            fields["changed"] = len(self.files)
        return state_document(**fields)

    def set_pr(self, head=SHA, state="OPEN", draft=False, body="ok", default="main", base="main",
               base_oid="c" * 40, changed=None):
        """Read 1 (and every read when no state2.json is set)."""
        self.pr = {"head": head, "state": state, "draft": draft, "body": body, "default": default,
                   "base": base, "base_oid": base_oid, "changed": changed}
        (self.dir / "state.json").write_text(json.dumps(self.state()))

    def set_files(self, pairs, second=None):
        """The file list; `second` is what the second fetch returns instead."""
        self.files = pairs
        (self.dir / "files.json").write_text(json.dumps(pairs))
        if second is not None:
            (self.dir / "files2.json").write_text(json.dumps(second))
        if self.pr:
            (self.dir / "state.json").write_text(json.dumps(self.state()))

    def set_state2(self, raw=None, errors=None, **changes):
        """Read 2: read 1's document with `changes` applied, or `raw` bytes as they are."""
        if raw is not None:
            (self.dir / "state2.json").write_bytes(raw)
            return
        fields = dict(self.pr)
        if fields.get("changed") is None:
            fields["changed"] = len(self.files)
        fields.update(changes)
        doc = state_document(**fields)
        if errors is not None:
            doc["errors"] = errors
        (self.dir / "state2.json").write_text(json.dumps(doc))

    def race_store(self, name, doc):
        """A receipt the stub files into the store between the check and the recheck."""
        race = self.dir / "race-store"
        race.mkdir()
        data = json.dumps(doc).encode("utf-8")
        (race / "store").write_text(str(self.store))
        (race / "target").write_text(name)
        (race / "receipt.json").write_bytes(data)
        (race / "index-line").write_text(index_line(self.store, self.store / name, data))

    def write(self, name, doc, raw=False, index=True):
        path = self.store / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = (doc if raw else json.dumps(doc)).encode("utf-8")
        path.write_bytes(data)
        if index:
            with (self.store / "review-run.index").open("a", encoding="utf-8") as handle:
                handle.write(index_line(self.store, path, data))

    def both(self):
        self.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
        self.write("sol/review-run.json", receipt("sol", "gpt-5.6-sol"))

    def command(self, sha=SHA, extra_env=None, url=URL, receipts=None, items=None):
        """The argv and environment of one run.

        No inherited LEDGER_* variable reaches the run: LEDGER_DB is this
        test's `<tmp>/ledger.db` unless `extra_env` names the variable.
        """
        extra_env = dict(extra_env or {})
        # The default head's repository serves the URL's, unless the test names its own.
        extra_env.setdefault("MERGE_TEST_REPOSITORY", str(DEFAULT_ORIGIN))
        # The real git, never the stub: a fixture may already have put the stub on PATH.
        real_git = shutil.which("git", path=os.pathsep.join(
            entry for entry in os.environ["PATH"].split(os.pathsep) if entry != str(self.bindir)
        ))
        env = receipt_rig.env(
            self.dir,
            PATH=f"{self.bindir}:{os.environ['PATH']}",
            MERGE_TEST_DIR=str(self.dir),
            MERGE_TEST_REAL_GIT=real_git,
            TMPDIR=str(self.tmp),
            **extra_env,
        )
        for key in [key for key in env if key.startswith("LEDGER_") and key not in extra_env]:
            del env[key]
        env.setdefault("LEDGER_DB", str(self.dir / "ledger.db"))
        argv = ["bash", str(self.script), url, sha, "--receipts", receipts or str(self.store), *self.extra_args]
        items = self.items if items is None else items
        if items is not None:
            argv += ["--items", items]
        return argv, env

    def run(self, sha=SHA, extra_env=None, url=URL, cwd=None, receipts=None, items=None, timeout=None):
        argv, env = self.command(sha=sha, extra_env=extra_env, url=url, receipts=receipts, items=items)
        return subprocess.run(
            argv,
            env=env,
            capture_output=True,
            text=True,
            cwd=cwd or self.dir,
            timeout=timeout,
        )

    def calls(self):
        log = self.dir / "gh.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def merges(self):
        return [c for c in self.calls() if c[:2] == ["pr", "merge"]]

    def git_fetches(self):
        log = self.dir / "git-fetch.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def events(self):
        log = self.dir / "events.log"
        return log.read_text().split() if log.exists() else []


@pytest.fixture
def rig(tmp_path, unrelated_seed):
    instance = Rig(tmp_path)
    instance.unrelated_seed = unrelated_seed
    return instance


def refused(result, rig, reason):
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert f"refused: {reason}" in result.stderr, result.stderr
    assert rig.merges() == []


# merge-pr.sh no longer runs the reader or the checks beside it (it calls the
# review-gate entry), so a case about what one of those programs decides runs
# that program itself. Each helper below runs one program once, on the inputs
# the case set on the rig, and returns its answer; none acts on the answer.


def run_program(rig, script, args, *, stdin=None, cwd=None, extra_env=None):
    _, env = rig.command(extra_env=extra_env)
    return subprocess.run(
        [sys.executable, "-I", str(rig.script.parent / script), *args],
        input=stdin, env=env, capture_output=True, text=True, cwd=cwd or rig.dir,
    )


def listed_files(rig, source="files.json", name="files.list") -> str:
    """The comparison list the verbs read: one JSON pair a line, GitHub's first 300."""
    pairs = json.loads((rig.dir / source).read_text())
    path = rig.dir / name
    path.write_text("".join(json.dumps(pair) + "\n" for pair in pairs[:300]))
    return str(path)


def pull_parts(url):
    owner, name, _, number = url.split("/")[3:]
    return owner, name, number


def reader_args(rig, verb, sha, url, receipts=None, files=None):
    owner, name, number = pull_parts(url)
    return [verb, sha, receipts or str(rig.store), number, "--files", files or listed_files(rig),
            "--owner", owner, "--repo", name]


def merge_verb(rig, sha=SHA, url=URL, cwd=None, extra_env=None, receipts=None):
    """`review_receipts.py merge` on the rig's first state read."""
    return run_program(rig, "review_receipts.py", reader_args(rig, "merge", sha, url, receipts),
                       stdin=(rig.dir / "state.json").read_text(), cwd=cwd, extra_env=extra_env)


def unrelated_verb(rig, sha=SHA, url=URL, cwd=None, extra_env=None, approved_head=None):
    """`review_receipts.py unrelated` on the rig's first state read."""
    args = reader_args(rig, "unrelated", sha, url)
    if approved_head is not None:
        args += ["--approved-head", approved_head]
    return run_program(rig, "review_receipts.py", args,
                       stdin=(rig.dir / "state.json").read_text(), cwd=cwd, extra_env=extra_env)


def fallback_verbs(rig, sha=SHA, url=URL, cwd=None, extra_env=None):
    """The `unrelated` verb's answer, with the `merge` verb's for the same inputs as `.gate`."""
    gate_answer = merge_verb(rig, sha=sha, url=url, cwd=cwd, extra_env=extra_env)
    result = unrelated_verb(rig, sha=sha, url=url, cwd=cwd, extra_env=extra_env)
    result.gate = gate_answer
    return result


def unrelated_after_update(rig, repo, approved, head, *, extra_env=None, files=None):
    """`run_unrelated`'s inputs (the pair approved at `approved`, the pull request at `head`),
    answered by the verbs. `run_unrelated` itself still runs merge-pr.sh, for the suite
    that imports it."""
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    stale_pair(rig, approved, files=files)
    env = {"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git"), **(extra_env or {})}
    return fallback_verbs(rig, sha=head, cwd=repo, extra_env=env)


def assert_fallback_eligible(gate):
    """The `merge` answer a carried approval answers: a stale head, or one family with the carry hint."""
    assert gate.returncode == 2, (gate.stdout, gate.stderr)
    assert gate.stdout.startswith("receipt_stale_head:") or (
        gate.stdout.startswith("receipt_one_family_only:") and "carry_candidate=1" in gate.stdout
    ), gate.stdout


def recheck_verb(rig, files_sha256, sha=SHA, url=URL, cwd=None, extra_env=None):
    """`review_receipts.py recheck`: state2.json and files2.json when the case set them."""
    state2 = rig.dir / "state2.json"
    files2 = "files2.json" if (rig.dir / "files2.json").exists() else "files.json"
    owner, name, number = pull_parts(url)
    return run_program(
        rig, "review_receipts.py",
        ["recheck", sha, str(rig.store), number, "--files", listed_files(rig, files2, "recheck.list"),
         "--state1", str(rig.dir / "state.json"), "--files-sha256", files_sha256,
         "--owner", owner, "--repo", name],
        stdin=(state2 if state2.exists() else rig.dir / "state.json").read_text(),
        cwd=cwd, extra_env=extra_env,
    )


def store_verb(rig, receipts=None, extra_env=None, cwd=None):
    return run_program(rig, "review_receipts.py", ["store", receipts or str(rig.store)],
                       extra_env=extra_env, cwd=cwd)


def identity_read(rig, extra_env=None):
    """One identity query, as the gh stub answers it."""
    _, env = rig.command(extra_env=extra_env)
    return subprocess.run(
        [str(rig.bindir / "gh"), "api", "graphql", "-f", "query=headRefName labels",
         "-f", "owner=example", "-f", "name=repo", "-F", "number=7"],
        env=env, capture_output=True, text=True,
    ).stdout


def runs_check(rig, sha=SHA, extra_env=None):
    """`merge_pr_runs.py`: the direct path's post-READY run check, given two identity reads."""
    extra_env = dict(extra_env or {})
    pinned = identity_read(rig, extra_env)
    again = identity_read(rig, extra_env)
    return run_program(
        rig, "merge_pr_runs.py",
        ["example", "repo", "7", sha, "--files", listed_files(rig), "--pinned", pinned, "--identity", again],
        stdin=(rig.dir / "state.json").read_text(), extra_env=extra_env,
    )


def base_check(rig, sha=SHA, base="main", extra_env=None):
    return run_program(rig, "base_in_head.py", ["example", "repo", sha, base], extra_env=extra_env)


def decisions_check(rig, items, approved=SHA, carried="", extra_env=None):
    """`merge_pr_decisions.py` against the row-item.sh beside the copied scripts."""
    return run_program(
        rig, "merge_pr_decisions.py",
        [str(rig.script.parent / "row-item.sh"), items, approved, carried, "merge-pr"], extra_env=extra_env,
    )


def record_verb(rig, head=SHA, approved=SHA, path="direct"):
    """`review_receipts.py reviewed-head-record` on the rig's store."""
    return run_program(rig, "review_receipts.py", [
        "reviewed-head-record", str(rig.store), "--repo", URL_REPO, "--pr", "7",
        "--head", head, "--approved", approved, "--path", path,
    ])


def files_sha256_of(result) -> str:
    """The digest in an accepting `merge` line, which `recheck` takes back."""
    verb_ok(result)
    return re.search(r" files_sha256=([0-9a-f]{64})", result.stdout).group(1)


# What merge-pr.sh says of the `--receipts` every Rig run passes.
RECEIPTS_WARNING = (
    "merge-pr: warning: --receipts is ignored; the review-gate entry reads the ledger, not a receipt store\n"
)


def stub_entry(rig, **plan):
    """test_merge_pr_swap's stub entry beside the rig's merge-pr.sh; by default a confirmed merge of URL at SHA."""
    (rig.script.parent / "merge_pr_gate.py").write_text(STUB_ENTRY)
    plan.setdefault("stdout", f"merge-pr: merged {URL} head={SHA} squash\n")
    (rig.script.parent / "entry-plan.json").write_text(json.dumps(plan))


def verb_ok(result):
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.startswith("ok"), (result.stdout, result.stderr)


def assert_unsuffixed(result):
    """The accept line ends at its files digest: no single-family or carried approval."""
    assert re.search(r" files_sha256=[0-9a-f]{64}\n\Z", result.stdout), result.stdout


def verb_refused(result, reason):
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout.startswith(reason), (result.stdout, result.stderr)


# The reviewed-head record in <store>/reviewed-heads.log, read here with the record grammar restated.
RECORD = re.compile(
    r"reviewed-head v1 attempt=([0-9a-f]{32}) repo=([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+) pr=([1-9][0-9]*)"
    r" head=([0-9a-f]{40}) approved=([0-9a-f]{40}) path=(direct|unrelated|train)"
)


def reviewed_log(store) -> Path:
    return Path(os.path.realpath(store)) / "reviewed-heads.log"


def records(store) -> list:
    """Every whole record in the store's reviewed-head log, as (attempt, repo, pr, head, approved, path)."""
    log = reviewed_log(store)
    if not log.exists():
        return []
    lines = log.read_text().split("\n")[:-1]
    return [match.groups() for match in map(RECORD.fullmatch, lines) if match]


def attempts(store) -> list:
    return [record[0] for record in records(store)]


def test_takes_no_lock(rig):
    stub_entry(rig)
    before = set(os.listdir(rig.dir))
    assert rig.run().returncode == 0
    assert set(os.listdir(rig.dir)) - before <= {receipt_rig.REFUSAL_LOG}
    assert "mkdir" not in SCRIPT.read_text().replace("no mkdir", "")


def test_missing_receipts_refuse(rig):
    verb_refused(merge_verb(rig), "receipt_missing")


def test_unparseable_receipt_refuses(rig):
    rig.both()
    rig.write("bad/review-run.json", "{not json", raw=True)
    verb_refused(merge_verb(rig), "receipt_unparseable")


@pytest.mark.parametrize("field", ["ci_run_id", "skills_ci_run_id"])
def test_malformed_ci_run_id_field_refuses(rig, field):
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    doc = receipt("sol", "gpt-5.6-sol")
    doc[field] = True
    rig.write("sol/review-run.json", doc)
    verb_refused(merge_verb(rig), "receipt_unparseable")


def test_malformed_ci_workflows_field_refuses(rig):
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    doc = receipt("sol", "gpt-5.6-sol")
    doc["ci_workflows"] = ["CI", "CI"]
    rig.write("sol/review-run.json", doc)
    verb_refused(merge_verb(rig), "receipt_unparseable")


def test_malformed_ci_first_field_refuses(rig):
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    doc = receipt("sol", "gpt-5.6-sol")
    doc["ci_first"] = 1
    rig.write("sol/review-run.json", doc)
    verb_refused(merge_verb(rig), "receipt_unparseable")


def test_stale_head_receipts_refuse(rig):
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6", head=OTHER))
    rig.write("sol/review-run.json", receipt("sol", "gpt-5.6-sol", head=OTHER))
    verb_refused(merge_verb(rig), "receipt_stale_head")


def repo_git(repo, *args, input_text=None):
    return subprocess.run(
        ["git", *args], cwd=repo, input=input_text, text=True, capture_output=True, check=True,
    ).stdout.strip()


def commit_all(repo, message):
    repo_git(repo, "add", ".")
    repo_git(repo, "commit", "-m", message)
    return repo_git(repo, "rev-parse", "HEAD")


# Condition (e)'s required jobs at the head: the long-suite inventory marks
# `test` long (required) and `other` not; `extra` adds a long job no run has.
LONG_SUITE_FILES = {
    "valid": (
        "test\tscripts/tests/test_review_run.py\tlong\nother\tbase.txt\n",
        "name: CI\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "    steps: [{run: 'true'}]\n  other:\n    runs-on: ubuntu-latest\n"
        "    steps: [{run: 'true'}]\n",
    ),
    "extra": (
        "test\tscripts/tests/test_review_run.py\tlong\nlint\tbase.txt\tlong\n",
        "name: CI\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "    steps: [{run: 'true'}]\n  lint:\n    runs-on: ubuntu-latest\n"
        "    steps: [{run: 'true'}]\n",
    ),
    "malformed": (
        "test\tscripts/tests/test_review_run.py\tlng\nother\tbase.txt\n",
        "name: CI\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n",
    ),
    "no-long-tier": (
        "test\tscripts/tests/test_review_run.py\nother\tbase.txt\n",
        "name: CI\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "  other:\n    runs-on: ubuntu-latest\n",
    ),
    # CI on pull requests touching scripts/**, the PR file's directory: the
    # head's own paths select it, so condition (e) needs a run from it.
    "pull-request": (
        "test\tscripts/tests/test_review_run.py\tlong\nother\tbase.txt\n",
        "name: CI\non:\n  pull_request:\n    paths: ['scripts/**']\njobs:\n  test:\n"
        "    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n  other:\n"
        "    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n",
    ),
    # CI on pull requests, ignoring docs and Markdown: the PR file is under
    # scripts/, which no paths-ignore pattern matches, so (e) needs CI's run.
    "pull-request-ignore": (
        "test\tscripts/tests/test_review_run.py\tlong\nother\tbase.txt\n",
        "name: CI\non:\n  pull_request:\n    paths-ignore: ['docs/**', '**/*.md']\njobs:\n  test:\n"
        "    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n  other:\n"
        "    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n",
    ),
    # CI on pull requests, ignoring scripts/**: every PR file is ignored, so
    # GitHub never starts CI and (e) does not need its run.
    "pull-request-ignore-all": (
        "test\tscripts/tests/test_review_run.py\tlong\nother\tbase.txt\n",
        "name: CI\non:\n  pull_request:\n    paths-ignore: ['scripts/**']\njobs:\n  test:\n"
        "    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n  other:\n"
        "    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n",
    ),
    # Skills CI: `test` is long; `lint` is the admission job, by its display name.
    "skills": (
        "test\tscripts/tests/test_review_run.py\tlong\nother\tbase.txt\n",
        "name: Skills CI\non: [push]\njobs:\n  lint:\n    name: skills lints\n"
        "    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n"
        "  test:\n    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n"
        "  other:\n    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n",
    ),
}
LONG_SUITE_PATHS = {
    "skills": (".github/skills-suite-inventory.txt", ".github/workflows/skills-ci.yml"),
}
CI_SUITE_PATHS = ("scripts/ci/suite-inventory.txt", ".github/workflows/ci.yml")


# A push-only workflow: the head has a workflow file, so condition (e) reads
# its post-READY runs; it selects no pull_request run of its own.
FIXTURE_WORKFLOW = (
    "name: Fixture\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
    "    steps: [{run: 'true'}]\n"
)


def write_workflows(repo, workflows):
    """The fixture's `.github/workflows`: True a push-only workflow, False none,
    `readme` a directory with no workflow file, `file` a file in its place."""
    directory = repo / ".github" / "workflows"
    if workflows is True:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "fixture.yml").write_text(FIXTURE_WORKFLOW)
    elif workflows == "readme":
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "README.md").write_text("no workflow here\n")
    elif workflows == "file":
        directory.parent.mkdir(parents=True, exist_ok=True)
        directory.write_text("not a directory\n")
    elif workflows is not False:
        raise AssertionError(workflows)


def unrelated_base(repo, remote, *, custom_merge_attribute=False, long_suite=None, workflows=True):
    """Build the base before any PR or base-update mutation, without host templates/config."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")

    def run(directory, *args):
        return subprocess.run(
            ["git", *args], cwd=directory, env=env, check=True, capture_output=True, text=True,
        ).stdout.strip()

    run(repo.parent, "init", "--bare", "--template=", str(remote))
    repo.mkdir()
    run(repo, "init", "--template=", "-b", "main")
    run(repo, "config", "user.name", "CI9 Fixture")
    run(repo, "config", "user.email", "ci9@example.invalid")
    run(repo, "remote", "add", "origin", str(remote))
    target = repo / "scripts" / "tests" / "test_review_run.py"
    target.parent.mkdir(parents=True)
    target.write_text("".join(f"line{number:02d}\n" for number in range(1, 21)))
    (repo / "base.txt").write_text("base\n")
    if custom_merge_attribute:
        (repo / ".gitattributes").write_text(f"* merge={custom_merge_attribute}\n")
    if long_suite is not None:
        inventory, workflow = LONG_SUITE_FILES[long_suite]
        inventory_path, workflow_path = LONG_SUITE_PATHS.get(long_suite, CI_SUITE_PATHS)
        for relative, text in ((inventory_path, inventory), (workflow_path, workflow)):
            (repo / relative).parent.mkdir(parents=True, exist_ok=True)
            (repo / relative).write_text(text)
    write_workflows(repo, workflows)
    run(repo, "add", ".")
    run(repo, "commit", "-m", "base")
    base = run(repo, "rev-parse", "HEAD")
    run(repo, "push", "-u", "origin", "main")
    return base


@pytest.fixture(scope="module")
def unrelated_seed(tmp_path_factory):
    # Only copy from this graph after construction; all variant commands use private paths.
    root = tmp_path_factory.mktemp("unrelated-seed")
    unrelated_base(root / "checkout", root / "origin.git")
    return root


def unrelated_history(
    rig, *, overlap=False, changed_patch=False, conflict_edit=False, custom_merge_attribute=False,
    long_suite=None, empty_before=0, empty_after=0, workflows=True,
):
    """A URL repository with A followed by a base merge H; optional one-condition defects.

    `overlap=True` is the #1122 shape: the base edits line20 of the PR's file
    and the PR's own diff stays byte-identical. `overlap="shift"` has the PR
    edit line10 and the base insert a line at the top, out of the hunk's
    context: the verbatim patch-id is unchanged and the hunk header moves by
    one line, which rule (B)'s hunk proof carries. `overlap="mode"` has the base make the PR's file executable
    (100644 to 100755) and change nothing else: the patch-id is unchanged and
    only the mode on the diff's `index` line differs. `empty_before` and
    `empty_after` add empty commits on the PR
    branch before and after the base merge. `workflows` is write_workflows'.
    """
    remote = rig.dir / "origin.git"
    repo = rig.dir / "checkout"
    seed = getattr(rig, "unrelated_seed", None)
    if seed is not None and not custom_merge_attribute and long_suite is None and workflows is True:
        # Whole private copies, including refs and index; no clone hardlinks or alternates.
        shutil.copytree(seed / "checkout", repo)
        shutil.copytree(seed / "origin.git", remote)
        repo_git(repo, "remote", "set-url", "origin", str(remote))
        base = repo_git(repo, "rev-parse", "HEAD")
    else:
        # These inputs change the root tree itself; retain their fresh construction.
        base = unrelated_base(
            repo, remote, custom_merge_attribute=custom_merge_attribute,
            long_suite=long_suite, workflows=workflows,
        )
    target = repo / "scripts" / "tests" / "test_review_run.py"

    repo_git(repo, "switch", "-c", "pr")
    pr_line = "line10" if overlap == "shift" else "line02"
    target.write_text(target.read_text().replace(f"{pr_line}\n", f"{pr_line}-pr\n"))
    approved = commit_all(repo, "pull request")
    repo_git(repo, "push", "-u", "origin", "pr")
    for number in range(empty_before):
        repo_git(repo, "commit", "--allow-empty", "-m", f"empty marker before merge {number}")

    repo_git(repo, "switch", "main")
    if overlap == "shift":
        target.write_text("line00-main\n" + target.read_text())
    elif overlap == "mode":
        target.chmod(0o755)
        repo_git(repo, "update-index", "--chmod=+x", str(target.relative_to(repo)))
    elif overlap:
        target.write_text(target.read_text().replace("line20\n", "line20-main\n"))
    else:
        (repo / "base.txt").write_text("base updated\n")
    commit_all(repo, "advance main")
    repo_git(repo, "push", "origin", "main")

    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-edit", "main")
    if conflict_edit:
        # Stable patch-id ignored this whitespace-only edit in the PR's patch; the exact tree does not.
        target.write_text(target.read_text().replace("line02-pr\n", "line02-pr  \n"))
        repo_git(repo, "add", str(target.relative_to(repo)))
        repo_git(repo, "commit", "--amend", "--no-edit")
    if changed_patch:
        target.write_text(target.read_text() + "changed after review\n")
        commit_all(repo, "change reviewed patch")
    for number in range(empty_after):
        repo_git(repo, "commit", "--allow-empty", "-m", f"empty marker after merge {number}")
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "origin", "pr")
    assert base != approved != head
    return repo, approved, head


def advance_unrelated_history(repo):
    """Add another clean base merge to the unrelated-update chain."""
    repo_git(repo, "switch", "main")
    base_file = repo / "base.txt"
    base_file.write_text(base_file.read_text() + "base update\n")
    commit_all(repo, "advance main again")
    repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-edit", "main")
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "origin", "pr")
    return head


def new_unrelated_repo(rig, text, path="scripts/tests/test_review_run.py", workflows=True):
    remote = rig.dir / "origin.git"
    repo = rig.dir / "checkout"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True, text=True)
    repo.mkdir()
    repo_git(repo, "init", "-b", "main")
    repo_git(repo, "config", "user.name", "CI9 Fixture")
    repo_git(repo, "config", "user.email", "ci9@example.invalid")
    repo_git(repo, "remote", "add", "origin", str(remote))
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    (repo / "base.txt").write_text("base\n")
    write_workflows(repo, workflows)
    base = commit_all(repo, "base")
    repo_git(repo, "push", "-u", "origin", "main")
    return repo, target, base


def reindent_side_branch_history(rig):
    before = "def gate(tokens):\n    for token in tokens:\n        if token == 'bad':\n            return False\n"
    reviewed = before + "    return True\n"
    changed = before + "        return True\n"
    repo, target, _ = new_unrelated_repo(rig, before)
    repo_git(repo, "switch", "-c", "pr")
    target.write_text(reviewed)
    approved = commit_all(repo, "reviewed PR")
    repo_git(repo, "switch", "-c", "side")
    target.write_text(changed)
    commit_all(repo, "reindent reviewed line")
    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-ff", "--no-edit", "side")
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "-u", "origin", "pr")
    return repo, approved, head


def off_base_second_parent_history(rig):
    repo, target, base = new_unrelated_repo(rig, "base\n")
    repo_git(repo, "switch", "-c", "pr")
    target.write_text("base\nreviewed\n")
    approved = commit_all(repo, "reviewed PR")

    repo_git(repo, "switch", "-c", "side", base)
    (repo / "base.txt").write_text("base advanced\n")
    side = commit_all(repo, "side copy of base update")

    repo_git(repo, "switch", "main")
    (repo / "base.txt").write_text("base advanced\n")
    commit_all(repo, "advance base independently")
    base_tip = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "origin", "main")

    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-ff", "--no-edit", "side")
    off_base_merge = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "merge", "--no-ff", "--no-edit", "main")
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "-u", "origin", "pr")
    return repo, approved, head, off_base_merge, side, base_tip


def rename_with_base_edit_history(rig):
    old_path = "scripts/tests/old_name.py"
    new_path = "scripts/tests/test_review_run.py"
    text = "".join(f"line{number:02d}\n" for number in range(1, 21))
    repo, old, _ = new_unrelated_repo(rig, text, path=old_path)
    repo_git(repo, "switch", "-c", "pr")
    repo_git(repo, "mv", old_path, new_path)
    approved = commit_all(repo, "rename PR path")
    repo_git(repo, "push", "-u", "origin", "pr")

    repo_git(repo, "switch", "main")
    old.write_text(old.read_text().replace("line01\n", "line01-base\n"))
    commit_all(repo, "edit old path on base")
    repo_git(repo, "push", "origin", "main")

    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-edit", "main")
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "origin", "pr")
    return repo, approved, head, [[new_path, old_path]]


def overlap_bad_merge_history(rig, shape):
    """Rule (B)'s overlap with a final PR diff byte-identical to A's, but one bad merge.

    The PR edits line02. M1 merges an unrelated base update and then edits
    line10 itself (an evil merge: its tree differs from merge-tree). The base
    then edits line20 and, for `evil`, makes the same line10 edit, so M2 merges
    cleanly; for `conflict` it edits line10 differently, M2 conflicts, and the
    resolution takes the base's line. Either way H's diff over the PR file is
    A's: only the conflict-free check refuses.
    """
    text = "".join(f"line{number:02d}\n" for number in range(1, 21))
    repo, target, _ = new_unrelated_repo(rig, text)
    repo_git(repo, "switch", "-c", "pr")
    target.write_text(target.read_text().replace("line02\n", "line02-pr\n"))
    approved = commit_all(repo, "reviewed PR")
    repo_git(repo, "push", "-u", "origin", "pr")

    repo_git(repo, "switch", "main")
    (repo / "base.txt").write_text("base updated\n")
    commit_all(repo, "base update one")
    repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-edit", "main")
    target.write_text(target.read_text().replace("line10\n", "line10-evil\n"))
    repo_git(repo, "add", str(target.relative_to(repo)))
    repo_git(repo, "commit", "--amend", "--no-edit")
    first_merge = repo_git(repo, "rev-parse", "HEAD")

    repo_git(repo, "switch", "main")
    line10 = "line10-evil\n" if shape == "evil" else "line10-main\n"
    target.write_text(
        target.read_text().replace("line10\n", line10).replace("line20\n", "line20-main\n")
    )
    commit_all(repo, "base update two")
    repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "pr")
    merged = subprocess.run(
        ["git", "merge", "--no-edit", "main"], cwd=repo, capture_output=True, text=True
    )
    if shape == "conflict":
        assert merged.returncode == 1, (merged.stdout, merged.stderr)
        resolved = "".join(
            f"line{number:02d}{'-pr' if number == 2 else ''}"
            f"{'-main' if number in (10, 20) else ''}\n"
            for number in range(1, 21)
        )
        target.write_text(resolved)
        repo_git(repo, "add", str(target.relative_to(repo)))
        repo_git(repo, "commit", "--no-edit")
    else:
        assert merged.returncode == 0, (merged.stdout, merged.stderr)
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "origin", "pr")
    parents = repo_git(repo, "show", "-s", "--format=%P", head).split()
    merge_tree = subprocess.run(
        ["git", "merge-tree", "--write-tree", *parents], cwd=repo, capture_output=True, text=True
    )
    bad_merge = head if shape == "conflict" else first_merge
    return repo, approved, head, bad_merge, merge_tree.returncode


LINES20 = "".join(f"line{number:02d}\n" for number in range(1, 21))


def rewrite(change):
    """A base step that rewrites the shared file's text with `change`."""
    return lambda repo, target: target.write_text(change(target.read_text()))


def shared_path_history(rig, text, reviewed, base_steps, *, resolve=None, after=None):
    """Rule (B)'s shared path: a PR edit of one file, then one update merge per base step.

    `text` is scripts/tests/test_review_run.py at the base and `reviewed` its
    text at A. Each base step changes main's tree (`step(repo, target)`), is
    committed and pushed, and the PR branch merges main. A merge that
    conflicts needs `resolve(repo, target)`, which leaves the resolution in
    the work tree. `after`, when given, maps the PR's file to one further
    commit on the PR branch. Returns (repo, approved, head).
    """
    repo, target, _ = new_unrelated_repo(rig, text)
    repo_git(repo, "switch", "-c", "pr")
    target.write_text(reviewed)
    approved = commit_all(repo, "reviewed PR")
    repo_git(repo, "push", "-u", "origin", "pr")
    for number, step in enumerate(base_steps, 1):
        repo_git(repo, "switch", "main")
        step(repo, target)
        commit_all(repo, f"base update {number}")
        repo_git(repo, "push", "origin", "main")
        repo_git(repo, "switch", "pr")
        merged = subprocess.run(
            ["git", "merge", "--no-edit", "main"], cwd=repo, capture_output=True, text=True
        )
        if merged.returncode != 0:
            assert resolve is not None, (merged.stdout, merged.stderr)
            resolve(repo, target)
            repo_git(repo, "add", "-A")
            repo_git(repo, "commit", "--no-edit")
    if after is not None:
        target.write_text(after(target.read_text()))
        commit_all(repo, "edit after the update")
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "origin", "pr")
    return repo, approved, head


# A base insertion that `git diff` and the update merge place differently,
# found by a search over small files. `git diff -U0` puts the base's three
# inserted lines right after the PR's line P (touching the PR's hunk), while
# merge-tree slides them further down, so the update merge is clean; the
# lines around P are unchanged, so (b)'s patch-id is too. Only the hunk
# proof's touch rule refuses it.
TOUCHING_BASE = "".join(
    line + "\n"
    for line in ("    pass", "    pass", "    pass", "G", "", "P", "G", "    pass", "    pass", "    pass", "G")
)
TOUCHING_INSERT = "G\n    pass\n    pass\n"


def invalid_parent_count_history(rig, shape, *, empty=0):
    """A reviewed PR head, then `empty` empty commits, then the shape under test.

    `empty` is an empty commit; `one-parent:<file>:<kept|reverted>` changes one
    byte of the PR file (`pr`) or of a file outside the PR (`other`) in a
    single-parent commit, and `reverted` adds a second single-parent commit
    that restores it, so the PR's patch is unchanged and only (d) can refuse.
    """
    repo, target, _ = new_unrelated_repo(rig, "base\n")
    repo_git(repo, "switch", "-c", "pr")
    target.write_text("base\nreviewed\n")
    approved = commit_all(repo, "reviewed PR")
    for number in range(empty):
        repo_git(repo, "commit", "--allow-empty", "-m", f"empty marker {number}")
    if shape == "empty":
        expected = 1
    elif shape.startswith("one-parent:"):
        _, which, outcome = shape.split(":")
        changed = target if which == "pr" else repo / "base.txt"
        before = changed.read_text()
        changed.write_text(before.replace("base\n", "basf\n", 1))
        commit_all(repo, "one-byte single-parent change")
        if outcome == "reverted":
            changed.write_text(before)
            commit_all(repo, "revert the one-byte change")
        expected = 1
    else:
        repo_git(repo, "switch", "-c", "side-one")
        repo_git(repo, "commit", "--allow-empty", "-m", "side one")
        repo_git(repo, "switch", "pr")
        repo_git(repo, "switch", "-c", "side-two")
        repo_git(repo, "commit", "--allow-empty", "-m", "side two")
        repo_git(repo, "switch", "pr")
        repo_git(repo, "merge", "--no-ff", "--no-edit", "side-one", "side-two")
        expected = 3
    head = repo_git(repo, "rev-parse", "HEAD")
    assert len(repo_git(repo, "show", "-s", "--format=%P", head).split()) == expected
    repo_git(repo, "push", "-u", "origin", "pr")
    return repo, approved, head, expected


def ci9_receipt(
    rig,
    lane,
    model,
    head,
    round_number,
    *,
    bugs=0,
    name=None,
    verdict="approved",
    files=None,
    directory_lane=None,
    marker=True,
    round_value=None,
    review_tier="code",
    **fields,
):
    files = files or [["scripts/tests/test_review_run.py", None]]
    doc = tiered(
        lane,
        model,
        review_tier,
        files=files,
        reviewed_head=head,
        round=round_number,
        open_bugs=bugs,
        verdict=verdict,
    )
    for key, value in fields.items():
        if value is DROP:
            doc.pop(key, None)
        else:
            doc[key] = value
    if round_value is DROP:
        doc.pop("round", None)
    elif round_value is not None:
        doc["round"] = round_value
    if marker:
        doc["round_order"] = "enforced"
    receipt_name = name or (
        f"pr-7-{directory_lane or lane}-r{round_number}/review-run.json"
    )
    rig.write(receipt_name, doc)
    return (rig.store / receipt_name).resolve()


def stale_pair(rig, approved, *, bugs=0, verdict="approved", files=None):
    files = files or [["scripts/tests/test_review_run.py", None]]
    rig.set_files(files)
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        approved,
        2,
        bugs=bugs,
        verdict=verdict,
        files=files,
    )
    ci9_receipt(
        rig,
        "sol",
        SOL,
        approved,
        2,
        bugs=bugs,
        verdict=verdict,
        files=files,
    )


def run_unrelated(rig, repo, approved, head, *, extra_env=None, files=None):
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    stale_pair(rig, approved, files=files)
    env = {"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git"), **(extra_env or {})}
    return rig.run(sha=head, cwd=repo, extra_env=env)


def carry_forward_history(
    rig, *, fix_reviewed=False, guard_fix=False, force_push=False, main_merge=None
):
    """A reviewed PR commit A, a fix head F, and optionally a later main merge H."""
    repo, target, base = new_unrelated_repo(rig, "line1\nline2\nline3\n", path="src/app.py")
    repo_git(repo, "switch", "-c", "pr")
    target.write_text("line1-reviewed\nline2\nline3\n")
    approved = commit_all(repo, "reviewed pull request")
    repo_git(repo, "push", "-u", "origin", "pr")

    if force_push:
        repo_git(repo, "switch", "-c", "replacement", base)
        target.write_text("line1-reviewed\nline2\nline3\n")
    if fix_reviewed:
        target.write_text(target.read_text().replace("line1-reviewed\n", "line1-fixed\n"))
        files = [["src/app.py", None]]
        if fix_reviewed == "both":
            test = repo / "tests" / "test_app.py"
            test.parent.mkdir(parents=True, exist_ok=True)
            test.write_text("def test_fix():\n    assert True\n")
            files.append(["tests/test_app.py", None])
    elif guard_fix:
        guard = repo / "scripts" / "merge-pr.sh"
        guard.parent.mkdir(parents=True, exist_ok=True)
        guard.write_text("#!/bin/sh\n")
        files = [["src/app.py", None], ["scripts/merge-pr.sh", None]]
    else:
        test = repo / "tests" / "test_app.py"
        test.parent.mkdir(parents=True, exist_ok=True)
        test.write_text("def test_fix():\n    assert True\n")
        files = [["src/app.py", None], ["tests/test_app.py", None]]
    fixed = commit_all(repo, "fix review finding")
    if force_push:
        repo_git(repo, "push", "--force", "origin", "HEAD:pr")
    else:
        repo_git(repo, "push", "origin", "pr")

    head = fixed
    if main_merge is not None:
        repo_git(repo, "switch", "main")
        if main_merge == "dirty":
            target.write_text(target.read_text().replace("line3\n", "line3-main\n"))
        else:
            base_file = repo / "base.txt"
            base_file.write_text(base_file.read_text() + "clean main update\n")
        commit_all(repo, "advance main")
        repo_git(repo, "push", "origin", "main")
        repo_git(repo, "switch", "pr")
        repo_git(repo, "merge", "--no-edit", "main")
        head = repo_git(repo, "rev-parse", "HEAD")
        repo_git(repo, "push", "origin", "pr")
    return repo, base, approved, fixed, head, files


def carry_forward_merge_history(rig, defect):
    """A reviewed A followed by a merge H that isolates one carry-chain guard."""
    repo, target, base = new_unrelated_repo(rig, "line1\nline2\nline3\n", path="src/app.py")
    repo_git(repo, "switch", "-c", "pr")
    target.write_text("line1-reviewed\nline2\nline3\n")
    approved = commit_all(repo, "reviewed pull request")
    repo_git(repo, "push", "-u", "origin", "pr")

    if defect == "second-parent":
        repo_git(repo, "switch", "-c", "off-base", base)
        (repo / "off-base.txt").write_text("not on main\n")
        commit_all(repo, "off-base side")
        repo_git(repo, "switch", "pr")
        repo_git(repo, "merge", "--no-edit", "--no-ff", "off-base")
    else:
        repo_git(repo, "switch", "main")
        if defect == "overlap":
            target.write_text("line1\nline2\nline3-main\n")
        else:
            (repo / "base.txt").write_text("base\nmain update\n")
        commit_all(repo, "advance main")
        repo_git(repo, "push", "origin", "main")
        repo_git(repo, "switch", "pr")
        if defect == "reconstruction":
            repo_git(repo, "merge", "--no-commit", "main")
            target.write_text(target.read_text().replace("line2\n", "line2-hidden\n"))
            commit_all(repo, "merge main with hidden reviewed-file edit")
        else:
            repo_git(repo, "merge", "--no-edit", "main")

    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "origin", "pr")
    files = [["src/app.py", None]]
    if defect == "reconstruction":
        files.append(["base.txt", None])
    elif defect == "second-parent":
        files.append(["off-base.txt", None])
    return repo, approved, head, files


def carry_forward_receipts(
    rig,
    approved,
    fixed,
    files,
    *,
    prior_head=None,
    prior=True,
    approving_verdict="approved",
    approving_bugs=0,
    approving_fields=None,
    current_verdict="approved",
    current_bugs=0,
    approving_tier="code",
    prior_tier="code",
    current_tier="code",
    prior_lane="sol",
    prior_model=SOL,
):
    reviewed_files = [["src/app.py", None]]
    rig.set_files(files)
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        approved,
        1,
        files=reviewed_files,
        verdict=approving_verdict,
        bugs=approving_bugs,
        review_tier=approving_tier,
        name="pr-7-claude-empirical-r1/review-run.json",
        **(approving_fields or {}),
    )
    if prior:
        ci9_receipt(
            rig, prior_lane, prior_model, prior_head or approved, 1, files=reviewed_files,
            bugs=1, verdict="changes_requested", review_tier=prior_tier,
            directory_lane="sol", name="pr-7-sol-r1/review-run.json",
        )
    ci9_receipt(
        rig,
        "sol",
        SOL,
        fixed,
        2,
        files=files,
        verdict=current_verdict,
        bugs=current_bugs,
        review_tier=current_tier,
        name="pr-7-sol-r2/review-run.json",
    )


def run_carry_forward(rig, repo, head, *, body="ok"):
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"), body=body)
    return fallback_verbs(rig, sha=head,
        cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})


def test_carry_forward_accepts_fix_outside_approving_family_reviewed_files(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(rig)
    carry_forward_receipts(rig, approved, fixed, files)

    result = run_carry_forward(rig, repo, head)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)


@pytest.mark.parametrize("invalid", ["verdict", "tier", "rereview-verdict"])
def test_carry_forward_requires_clean_approvals_at_the_required_tier(rig, invalid):
    repo, _, approved, fixed, head, files = carry_forward_history(rig)
    options = {}
    if invalid == "verdict":
        options.update(approving_verdict="changes_requested", approving_bugs=1)
    elif invalid == "tier":
        options["approving_fields"] = {"tier": "docs"}
    else:
        options.update(current_verdict="changes_requested", current_bugs=1)
    carry_forward_receipts(rig, approved, fixed, files, **options)

    result = run_carry_forward(rig, repo, head)

    verb_refused(result.gate, "receipt_one_family_only")


def test_carry_forward_refuses_when_fix_touches_approving_family_reviewed_file(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(rig, fix_reviewed=True)
    carry_forward_receipts(rig, approved, fixed, files)

    result = run_carry_forward(rig, repo, head)

    verb_refused(result, "receipt_carry_forward_reviewed_file_touched: src/app.py")


@pytest.mark.parametrize("base_case", ["missing", "older"])
def test_carry_forward_requires_rereview_base_at_or_after_approval(rig, base_case):
    repo, base, approved, fixed, head, files = carry_forward_history(rig)
    carry_forward_receipts(
        rig,
        approved,
        fixed,
        files,
        prior=base_case != "missing",
        prior_head=base if base_case == "older" else approved,
    )

    result = run_carry_forward(rig, repo, head)

    verb_refused(result.gate, "receipt_one_family_only")
    if base_case == "missing":
        assert "carry_candidate=1" not in result.gate.stdout


def test_carry_forward_clean_rereview_supersedes_previous_round_bug(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(rig)
    carry_forward_receipts(rig, approved, fixed, files)

    result = run_carry_forward(rig, repo, head)

    assert_ci9_acceptance(result, rig, head)


def test_carry_forward_does_not_supersede_another_lanes_open_bug(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(rig)
    carry_forward_receipts(rig, approved, fixed, files)
    bug = ci9_receipt(
        rig, "codex", CODEX, approved, 1, files=[["src/app.py", None]],
        bugs=1, verdict="changes_requested", name="pr-7-codex-r1/review-run.json",
    )

    result = run_carry_forward(rig, repo, head)

    verb_refused(result.gate, "receipt_one_family_only")
    assert f"open_bug_without_waiver: {bug}" in result.stdout


def test_carry_forward_requires_carried_approval_at_final_guard_tier(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(rig, guard_fix=True)
    carry_forward_receipts(
        rig, approved, fixed, files, prior_tier="guard", current_tier="guard"
    )

    result = run_carry_forward(rig, repo, head)

    verb_refused(result.gate, "receipt_one_family_only")
    assert "receipt_tier_below_diff:" in result.stdout
    assert "the pull request's files need guard (scripts/merge-pr.sh)" in result.stdout


def test_carry_forward_sol_fallback_round_uses_directory_lane(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(rig)
    carry_forward_receipts(
        rig, approved, fixed, files, prior_lane="codex", prior_model=CODEX
    )

    result = run_carry_forward(rig, repo, head)

    assert_ci9_acceptance(result, rig, head)


@pytest.mark.parametrize(
    ("defect", "reason"),
    [
        pytest.param("second-parent", "is not an ancestor of the pull request base", id="second-parent"),
        pytest.param("reconstruction", "differs from merge-tree", id="reconstruction"),
        pytest.param("overlap", "receipt_carry_forward_reviewed_file_touched: src/app.py", id="overlap"),
    ],
)
def test_carry_forward_merge_commit_enforces_each_chain_guard(rig, defect, reason):
    repo, approved, head, files = carry_forward_merge_history(rig, defect)
    carry_forward_receipts(rig, approved, head, files)

    result = run_carry_forward(rig, repo, head)

    expected = (
        "receipt_carry_forward_reviewed_file_touched: src/app.py"
        if defect == "overlap"
        else "receipt_one_family_only"
    )
    verb_refused(result if defect == "overlap" else result.gate, expected)
    assert reason in result.stdout


def test_carry_forward_refuses_when_approval_is_off_first_parent_chain(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(rig, force_push=True)
    carry_forward_receipts(rig, approved, fixed, files)

    result = run_carry_forward(rig, repo, head)

    verb_refused(result.gate, "receipt_one_family_only")


def test_exact_two_family_fix_reviews_preempt_carry_forward_before_main_merge(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(
        rig, fix_reviewed=True, main_merge="clean"
    )
    carry_forward_receipts(rig, approved, fixed, files)
    ci9_receipt(
        rig, "claude-empirical", SONNET, fixed, 2, files=files,
        name="pr-7-claude-empirical-r2/review-run.json",
    )

    result = run_carry_forward(rig, repo, head)

    assert_ci9_acceptance(result, rig, head)


@pytest.mark.parametrize("main_merge", [None, "clean"])
def test_carry_head_nearer_than_exact_clean_pair_carries(rig, main_merge):
    """Both families approve A clean, a fix follows, and only Sol re-reviews it."""
    repo, _, approved, fixed, head, files = carry_forward_history(rig, main_merge=main_merge)
    carry_forward_receipts(rig, approved, fixed, files, prior=False)
    ci9_receipt(
        rig, "sol", SOL, approved, 1, files=[["src/app.py", None]],
        name="pr-7-sol-r1/review-run.json",
    )

    result = run_carry_forward(rig, repo, head)

    assert_ci9_acceptance(result, rig, head)
    assert result.stdout.startswith(accepted_line(fixed, head))


def test_exact_clean_pair_nearer_than_carry_head_takes_exact_path(rig):
    repo, _, approved, fixed, _, files = carry_forward_history(rig)
    carry_forward_receipts(rig, approved, fixed, files)
    target = repo / "src" / "app.py"
    target.write_text(target.read_text().replace("line2\n", "line2-fixed\n"))
    paired = commit_all(repo, "fix a reviewed file")
    repo_git(repo, "switch", "main")
    base_file = repo / "base.txt"
    base_file.write_text(base_file.read_text() + "clean main update\n")
    commit_all(repo, "advance main")
    repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-edit", "main")
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "origin", "pr")
    ci9_receipt(
        rig, "claude-empirical", SONNET, paired, 2, files=files,
        name="pr-7-claude-empirical-r2/review-run.json",
    )
    ci9_receipt(rig, "sol", SOL, paired, 3, files=files, name="pr-7-sol-r3/review-run.json")

    result = run_carry_forward(rig, repo, head)

    assert_ci9_acceptance(result, rig, head)
    assert result.stdout.startswith(accepted_line(paired, head))


def test_carry_forward_recheck_refuses_when_a_nearer_carry_head_appears(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(rig, main_merge="clean")
    carry_forward_receipts(rig, approved, fixed, files)
    first = run_carry_forward(rig, repo, head)
    assert first.stdout.startswith(accepted_line(fixed, head)), first.stdout
    late = tiered(
        "sol", SOL, "code", files=files, reviewed_head=head, round=3, round_order="enforced"
    )
    rig.write("pr-7-sol-r3/review-run.json", late)

    result = unrelated_verb(rig, sha=head, cwd=repo, approved_head=fixed,
                            extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})

    verb_refused(result, f"unrelated_update_refused: a approved_head_moved: expected={fixed} selected={head}\n")


@pytest.mark.parametrize("main_merge", ["clean", "dirty"])
def test_carry_forward_composes_with_ci9_main_merge_proof(rig, main_merge):
    repo, _, approved, fixed, head, files = carry_forward_history(rig, main_merge=main_merge)
    carry_forward_receipts(rig, approved, fixed, files)

    result = run_carry_forward(rig, repo, head)

    if main_merge == "clean":
        assert_ci9_acceptance(result, rig, head)
    else:
        verb_refused(result.gate, "receipt_stale_head")
        assert "unrelated_update_refused: b verbatim patch-id differs:" in result.stdout


def accepted_line(approved, head, conditions="a,b,c,d,e"):
    """The start of the `unrelated` verb's accepting line."""
    return f"ok unrelated approved={approved} head={head} conditions={conditions} "


def exact_fix_pair_receipts(rig, approved, fixed, files):
    """Both families approve A; Claude r2 and Codex r1 approve the fix F clean."""
    rig.set_files(files)
    reviewed = [["src/app.py", None]]
    ci9_receipt(
        rig, "claude-empirical", SONNET, approved, 1, files=reviewed,
        name="pr-7-claude-empirical-r1/review-run.json",
    )
    ci9_receipt(rig, "sol", SOL, approved, 1, files=reviewed, name="pr-7-sol-r1/review-run.json")
    ci9_receipt(
        rig, "claude-empirical", SONNET, fixed, 2, files=files,
        name="pr-7-claude-empirical-r2/review-run.json",
    )
    ci9_receipt(rig, "codex", CODEX, fixed, 1, files=files, name="pr-7-codex-r1/review-run.json")


def test_refusing_nearer_carry_falls_back_to_the_exact_pair(rig):
    """A nearer carry head whose fix chain refuses does not strand the exact pair at F."""
    repo, _, approved, fixed, head, files = carry_forward_history(
        rig, fix_reviewed=True, main_merge="clean"
    )
    exact_fix_pair_receipts(rig, approved, fixed, files)
    ci9_receipt(rig, "sol", SOL, head, 2, files=files, name="pr-7-sol-r2/review-run.json")

    result = run_carry_forward(rig, repo, head)

    assert_ci9_acceptance(result, rig, head)
    assert result.stdout.startswith(accepted_line(fixed, head))


def test_no_valid_candidate_refuses_with_the_nearest_candidates_reason(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(rig, fix_reviewed="both")
    rig.set_files(files)
    reviewed = [["src/app.py", None]]
    ci9_receipt(
        rig, "claude-empirical", SONNET, approved, 1, files=reviewed,
        name="pr-7-claude-empirical-r1/review-run.json",
    )
    ci9_receipt(rig, "sol", SOL, approved, 1, files=reviewed, name="pr-7-sol-r1/review-run.json")
    ci9_receipt(rig, "sol", SOL, fixed, 2, files=files, name="pr-7-sol-r2/review-run.json")

    result = run_carry_forward(rig, repo, head)

    verb_refused(result, "receipt_carry_forward_reviewed_file_touched: src/app.py")
    # A sol re-review never carries a claude approval across a touched file
    # (the delta carry's clause 1), so the LBR1 refusal stands and names it.
    assert result.stdout.startswith(
        "receipt_carry_forward_reviewed_file_touched: src/app.py (carry_delta withheld: clause 1: "
    ), result.stdout


def test_exact_pair_invalid_and_no_carry_candidate_refuses_by_the_exact_reason(rig):
    # The clean main merge makes the head stale:
    # an unmarked round 2 at the head gives no carry hint.
    repo, _, approved, fixed, head, files = carry_forward_history(rig, main_merge="clean")
    rig.set_files(files)
    reviewed = [["src/app.py", None]]
    claude = ci9_receipt(
        rig, "claude-empirical", SONNET, approved, 1, files=reviewed,
        name="pr-7-claude-empirical-r1/review-run.json",
    )
    ci9_receipt(rig, "sol", SOL, approved, 1, files=reviewed, name="pr-7-sol-r1/review-run.json")
    ci9_receipt(
        rig, "sol", SOL, fixed, 2, files=files, marker=False, name="pr-7-sol-r2/review-run.json"
    )

    result = run_carry_forward(rig, repo, head)

    assert result.returncode == 2, (result.stdout, result.stderr)
    lines = result.stdout.splitlines()
    assert lines[0].startswith(
        f"unrelated_update_refused: a receipt_changed_files_mismatch: {claude} "
    ), result.stdout
    verb_refused(result.gate, "receipt_stale_head:")


def test_carry_with_no_both_family_head_is_accepted(rig):
    repo, target, _ = new_unrelated_repo(rig, "line1\nline2\nline3\n", path="src/app.py")
    repo_git(repo, "switch", "-c", "pr")
    target.write_text("line1-reviewed\nline2\nline3\n")
    approved = commit_all(repo, "reviewed pull request")
    repo_git(repo, "push", "-u", "origin", "pr")
    (repo / "src" / "extra.py").write_text("EXTRA = 1\n")
    extended = commit_all(repo, "add a second module")
    repo_git(repo, "push", "origin", "pr")
    test = repo / "tests" / "test_app.py"
    test.parent.mkdir(parents=True, exist_ok=True)
    test.write_text("def test_fix():\n    assert True\n")
    fixed = commit_all(repo, "fix review finding")
    repo_git(repo, "push", "origin", "pr")
    files = [["src/app.py", None], ["src/extra.py", None], ["tests/test_app.py", None]]
    rig.set_files(files)
    ci9_receipt(
        rig, "claude-empirical", SONNET, approved, 1, files=[["src/app.py", None]],
        name="pr-7-claude-empirical-r1/review-run.json",
    )
    ci9_receipt(
        rig, "sol", SOL, extended, 1, files=files[:2], bugs=1, verdict="changes_requested",
        name="pr-7-sol-r1/review-run.json",
    )
    ci9_receipt(rig, "sol", SOL, fixed, 2, files=files, name="pr-7-sol-r2/review-run.json")

    result = run_carry_forward(rig, repo, fixed)

    assert_ci9_acceptance(result, rig, fixed)
    assert result.stdout.startswith(accepted_line(fixed, fixed))


def test_nearer_valid_exact_pair_wins_over_a_farther_valid_carry_head(rig):
    repo, _, approved, fixed, paired, files = carry_forward_history(rig, main_merge="clean")
    head = advance_unrelated_history(repo)
    carry_forward_receipts(rig, approved, fixed, files)
    ci9_receipt(
        rig, "claude-empirical", SONNET, paired, 2, files=files,
        name="pr-7-claude-empirical-r2/review-run.json",
    )
    ci9_receipt(rig, "sol", SOL, paired, 3, files=files, name="pr-7-sol-r3/review-run.json")

    result = run_carry_forward(rig, repo, head)

    assert_ci9_acceptance(result, rig, head)
    assert result.stdout.startswith(accepted_line(paired, head))


def test_invalid_nearest_exact_pair_is_not_rescued_by_a_farther_carry_head(rig):
    repo, _, approved, fixed, paired, files = carry_forward_history(rig, main_merge="clean")
    head = advance_unrelated_history(repo)
    carry_forward_receipts(rig, approved, fixed, files)
    ci9_receipt(
        rig, "claude-empirical", SONNET, paired, 2, files=files,
        name="pr-7-claude-empirical-r2/review-run.json",
    )
    bug = ci9_receipt(
        rig, "sol", SOL, paired, 3, files=files, bugs=1, verdict="changes_requested",
        name="pr-7-sol-r3/review-run.json",
    )

    result = run_carry_forward(rig, repo, head)

    assert_ci9_refusal(result, rig, f"unrelated_update_refused: a open_bug_without_waiver: {bug}")


def test_carry_never_substitutes_an_older_approval_when_the_nearest_chain_refuses(rig):
    repo, target, _ = new_unrelated_repo(rig, "line1\nline2\nline3\n", path="src/app.py")
    repo_git(repo, "switch", "-c", "pr")
    target.write_text("line1-reviewed\nline2\nline3\n")
    first = commit_all(repo, "reviewed pull request")
    repo_git(repo, "push", "-u", "origin", "pr")
    extra = repo / "src" / "extra.py"
    extra.write_text("EXTRA = 1\n")
    second = commit_all(repo, "add a second module")
    repo_git(repo, "push", "origin", "pr")
    extra.write_text("EXTRA = 2\n")
    fixed = commit_all(repo, "fix the second module")
    repo_git(repo, "push", "origin", "pr")
    files = [["src/app.py", None], ["src/extra.py", None]]
    rig.set_files(files)
    ci9_receipt(
        rig, "claude-empirical", SONNET, first, 1, files=[["src/app.py", None]],
        name="pr-7-claude-empirical-r1/review-run.json",
    )
    ci9_receipt(
        rig, "claude-empirical", SONNET, second, 2, files=files,
        name="pr-7-claude-empirical-r2/review-run.json",
    )
    ci9_receipt(
        rig, "sol", SOL, second, 1, files=files, bugs=1, verdict="changes_requested",
        name="pr-7-sol-r1/review-run.json",
    )
    ci9_receipt(rig, "sol", SOL, fixed, 2, files=files, name="pr-7-sol-r2/review-run.json")

    result = run_carry_forward(rig, repo, fixed)

    verb_refused(result, "receipt_carry_forward_reviewed_file_touched: src/extra.py")


def test_recheck_ignores_a_newcomer_whose_proof_fails(rig):
    repo, _, approved, fixed, head, files = carry_forward_history(
        rig, fix_reviewed=True, main_merge="clean"
    )
    exact_fix_pair_receipts(rig, approved, fixed, files)
    first = run_carry_forward(rig, repo, head)
    assert first.stdout.startswith(accepted_line(fixed, head)), first.stdout
    late = tiered(
        "sol", SOL, "code", files=files, reviewed_head=head, round=2, round_order="enforced"
    )
    rig.write("pr-7-sol-r2/review-run.json", late)

    result = unrelated_verb(rig, sha=head, cwd=repo, approved_head=fixed,
                            extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.startswith(accepted_line(fixed, head)), result.stdout


def configured_merge_driver(rig, name="fixture-driver"):
    home = rig.dir / "driver-home"
    home.mkdir()
    marker = rig.dir / "merge-driver-ran"
    driver = rig.dir / "merge-driver.sh"
    driver.write_text(f"#!/bin/sh\n: > {shlex.quote(str(marker))}\nexit 0\n")
    driver.chmod(0o755)
    (home / ".gitconfig").write_text(
        f"[merge]\n\tdefault = {name}\n"
        f'[merge "{name}"]\n\tdriver = {shlex.quote(str(driver))}\n'
    )
    return home, marker


def push_side_head(repo, approved, kind):
    """Create and publish an off-chain receipt head, then restore branch `pr`."""
    branch = f"side-{kind}"
    if kind == "recreated":
        parent = repo_git(repo, "rev-parse", f"{approved}^")
        repo_git(repo, "switch", "-c", branch, parent)
        target = repo / "scripts" / "tests" / "test_review_run.py"
        target.write_text(
            repo_git(repo, "show", f"{approved}:scripts/tests/test_review_run.py") + "\n"
        )
        side = commit_all(repo, "recreate reviewed tree")
    else:
        repo_git(repo, "switch", "-c", branch, approved)
        if kind == "empty":
            repo_git(repo, "commit", "--allow-empty", "-m", "equal-tree side head")
        elif kind == "different":
            (repo / "side.txt").write_text("different code\n")
            commit_all(repo, "different-code side head")
        else:
            raise AssertionError(kind)
        side = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "-u", "origin", branch)
    repo_git(repo, "switch", "pr")
    return side


def ci9_result(rig, repo, head, *, body="ok"):
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"), body=body)
    return fallback_verbs(rig, sha=head,
        cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})


def assert_ci9_refusal(result, rig, expected):
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout.splitlines()[0] == expected
    verb_refused(result.gate, "receipt_stale_head:")


def assert_ci9_acceptance(result, rig, head):
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.startswith("ok unrelated approved="), result.stdout
    assert f" head={head} " in result.stdout, result.stdout
    assert_fallback_eligible(result.gate)


def rebased_q_history(rig):
    """A at B0, Q rebased onto B2, while H merges A directly with B3."""
    repo, target, _ = new_unrelated_repo(
        rig, "".join(f"line{number:02d}\n" for number in range(1, 21))
    )
    repo_git(repo, "switch", "-c", "pr")
    target.write_text(target.read_text().replace("line02\n", "line02-pr\n"))
    approved = commit_all(repo, "reviewed PR")
    repo_git(repo, "push", "-u", "origin", "pr")

    repo_git(repo, "switch", "main")
    for number in (1, 2):
        (repo / "base.txt").write_text(f"base {number}\n")
        commit_all(repo, f"base {number}")
    base_two = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "switch", "-c", "rebased-q", base_two)
    repo_git(repo, "cherry-pick", approved)
    q_head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "-u", "origin", "rebased-q")

    repo_git(repo, "switch", "main")
    (repo / "base.txt").write_text("base 3\n")
    commit_all(repo, "base 3")
    repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-edit", "main")
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "origin", "pr")
    return repo, approved, q_head, head


def evil_merge_history(rig):
    """Conditions (b) and (c) pass; only reconstruction of E1 catches its edit."""
    repo, pr_file, base = new_unrelated_repo(rig, "pr base\n", path="pr.txt")
    (repo / "base-only.txt").write_text("v1\n")
    repo_git(repo, "add", ".")
    repo_git(repo, "commit", "--amend", "--no-edit")
    base = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "--force", "origin", "main")

    repo_git(repo, "switch", "-c", "pr")
    pr_file.write_text("pr reviewed\n")
    approved = commit_all(repo, "reviewed PR")
    repo_git(repo, "push", "-u", "origin", "pr")

    repo_git(repo, "switch", "main")
    (repo / "other.txt").write_text("B1\n")
    commit_all(repo, "B1")
    repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-edit", "main")
    (repo / "base-only.txt").write_text("v2\n")
    repo_git(repo, "add", "base-only.txt")
    repo_git(repo, "commit", "--amend", "--no-edit")
    evil = repo_git(repo, "rev-parse", "HEAD")

    repo_git(repo, "switch", "main")
    (repo / "base-only.txt").write_text("v2\n")
    commit_all(repo, "B2")
    repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-edit", "main")
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "--force", "origin", "pr")
    return repo, approved, evil, head


def test_unrelated_update_accepts_only_when_all_five_conditions_hold(rig):
    repo, approved, head = unrelated_history(rig)
    assert repo_git(repo, "remote", "get-url", "origin") == str(rig.dir / "origin.git"), (
        "origin must name the private remote, never the seed"
    )
    base = repo_git(repo, "rev-parse", f"{approved}^")
    object_path = Path("objects") / base[:2] / base[2:]
    for git_dir, seed_dir in (
        (repo / ".git", rig.unrelated_seed / "checkout" / ".git"),
        (rig.dir / "origin.git", rig.unrelated_seed / "origin.git"),
    ):
        assert not (git_dir / object_path).samefile(seed_dir / object_path), (
            "copies must not hardlink seed objects"
        )
    result = unrelated_after_update(rig, repo, approved, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert_unsuffixed(result)

    # A later fixture must not inherit this test's checkout, index, config, hooks or refs.
    target = Path("scripts/tests/test_review_run.py")
    clean_text = (repo / target).read_text()
    (repo / target).write_text("private checkout edit\n")
    repo_git(repo, "add", str(target))
    repo_git(repo, "config", "test.private", "first copy only")
    (repo / ".git" / "hooks").mkdir()
    (repo / ".git" / "hooks" / "pre-commit").write_text("private hook\n")
    repo_git(repo, "update-ref", "refs/heads/private-only/probe", head)
    repo_git(rig.dir / "origin.git", "update-ref", "refs/heads/private-only/probe", head)

    later = fresh_rig(rig.dir, "later")
    later.unrelated_seed = rig.unrelated_seed
    later_repo, later_approved, later_head = unrelated_history(later, overlap="mode")
    assert (later_repo / target).read_text() == clean_text, "shared seed leaked a checkout write"
    for private_repo in (later_repo, later.dir / "origin.git"):
        assert repo_git(private_repo, "for-each-ref", "refs/heads/private-only") == "", (
            "shared writable ref leaked between copies"
        )
    for private in (rig, later):
        checkout = private.dir / "checkout"
        assert repo_git(checkout, "remote", "get-url", "origin") == str(private.dir / "origin.git"), (
            "origin must name the private remote, never the seed"
        )
        for git_dir in (checkout / ".git", private.dir / "origin.git"):
            assert not (git_dir / "objects" / "info" / "alternates").exists()
    assert repo_git(later_repo, "status", "--porcelain") == ""
    assert "test.private=" not in repo_git(later_repo, "config", "--local", "--list")
    assert not (later_repo / ".git" / "hooks" / "pre-commit").exists()
    for relative in (".git/index", ".git/config", ".git/refs/heads/pr"):
        assert not (repo / relative).samefile(later_repo / relative), relative
    assert (rig.unrelated_seed / "checkout" / target).read_text() == "".join(
        f"line{number:02d}\n" for number in range(1, 21)
    ), "variant wrote to the shared seed"
    later_result = unrelated_after_update(later, later_repo, later_approved, later_head)
    verb_refused(later_result.gate, "receipt_stale_head")
    assert later_result.stdout.splitlines()[0] == (
        "unrelated_update_refused: c base update touches PR path(s): "
        "scripts/tests/test_review_run.py; shared path scripts/tests/test_review_run.py: "
        "main's diff is not an in-place change of a regular text file (old mode 100644)"
    )


def test_unrelated_update_fetches_url_repository_not_configured_origin(rig):
    repo, approved, head = unrelated_history(rig)
    wrong = rig.dir / "wrong-origin.git"
    subprocess.run(["git", "init", "--bare", str(wrong)], check=True, capture_output=True, text=True)
    repo_git(repo, "remote", "set-url", "origin", str(wrong))

    result = unrelated_after_update(rig, repo, approved, head)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    fetches = rig.git_fetches()
    # The proof fetches A, H and the state read's API base tip.
    assert len(fetches) == 3, fetches
    assert all("https://github.com/example/repo.git" in call for call in fetches), fetches
    assert all("origin" not in call for call in fetches), fetches


def test_proof_fetch_uses_only_scoped_github_credentials(rig, reader, monkeypatch):
    inherited = {
        "GIT_EXTERNAL_DIFF": "/tmp/untrusted-diff",
        "GIT_DIFF_OPTS": "--stat",
        "GIT_ASKPASS": "/tmp/untrusted-askpass",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: Bearer TOP_SECRET_TOKEN",
        "GIT_SSH_COMMAND": "ssh -o ProxyCommand=untrusted",
    }
    for key, value in inherited.items():
        monkeypatch.setenv(key, value)

    calls = []
    oid = "a" * 40

    def command(condition, argv, *, data=None, env=None):
        calls.append((condition, argv, data, dict(env)))
        return (oid + "\n").encode() if "rev-parse" in argv else b""

    monkeypatch.setattr(reader, "_command", command)
    assert reader._fetch_exact("/tmp/proof.git", "https://github.com/example/repo.git", oid, "approved") == (
        "refs/merge-pr-proof/approved"
    )

    assert len(calls) == 2
    fetch = calls[0]
    verify = calls[1]
    assert "fetch" in fetch[1]
    assert fetch[3]["GIT_CONFIG_COUNT"] == "2"
    assert [(fetch[3][f"GIT_CONFIG_KEY_{number}"], fetch[3][f"GIT_CONFIG_VALUE_{number}"])
            for number in range(2)] == [
        ("credential.helper", ""),
        ("credential.https://github.com.helper", "!gh auth git-credential"),
    ]
    assert {key for key in fetch[3] if key.startswith("GIT_")} == {
        "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_KEY_1", "GIT_CONFIG_VALUE_1",
    }
    assert {key for key in verify[3] if key.startswith("GIT_")} == {
        "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL",
    }
    all_argv = "\n".join(" ".join(call[1]) for call in calls)
    assert "TOP_SECRET_TOKEN" not in all_argv
    assert "http.extraHeader" not in all_argv


def test_unrelated_update_ignores_inherited_external_diff(rig, reader, monkeypatch):
    repo, approved, head = unrelated_history(rig, changed_patch=True)
    marker = rig.dir / "external-diff-ran"
    driver = rig.dir / "external-diff.sh"
    driver.write_text(
        "#!/bin/sh\n"
        f": > {shlex.quote(str(marker))}\n"
        "printf '%s\n' 'diff --git a/proof.txt b/proof.txt' "
        "'index 1111111..2222222 100644' '--- a/proof.txt' '+++ b/proof.txt' "
        "'@@ -1 +1 @@' '-old' '+new'\n"
    )
    driver.chmod(0o755)

    with monkeypatch.context() as inherited:
        inherited.setenv("GIT_EXTERNAL_DIFF", str(driver))
        inherited.setenv("GIT_DIFF_OPTS", "--stat")
        proof_env = reader._proof_git_environment()
        assert "GIT_EXTERNAL_DIFF" not in proof_env
        assert "GIT_DIFF_OPTS" not in proof_env
        result = unrelated_after_update(
            rig,
            repo,
            approved,
            head,
            extra_env={"GIT_EXTERNAL_DIFF": str(driver), "GIT_DIFF_OPTS": "--stat"},
        )

    assert not marker.exists(), "inherited GIT_EXTERNAL_DIFF executed during proof"
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0].startswith("unrelated_update_refused: b verbatim patch-id differs:")

    forced_env = reader._proof_git_environment()
    forced_env["GIT_EXTERNAL_DIFF"] = str(driver)
    monkeypatch.setattr(reader, "_proof_git_environment", lambda **_kwargs: forced_env)
    reader._patch_id(str(repo / ".git"), approved, head)
    assert not marker.exists(), "--no-ext-diff did not block an injected external diff"

def test_unrelated_update_neutralizes_ambient_merge_driver(rig, reader, monkeypatch):
    repo = rig.dir / "driver-repo"
    repo.mkdir()
    repo_git(repo, "init", "-b", "main")
    repo_git(repo, "config", "user.name", "CI9 Fixture")
    repo_git(repo, "config", "user.email", "ci9@example.invalid")
    (repo / ".gitattributes").write_text("conflict.txt merge=fixture-driver\n")
    (repo / "conflict.txt").write_text("base\n")
    commit_all(repo, "base")
    repo_git(repo, "switch", "-c", "left")
    (repo / "conflict.txt").write_text("left\n")
    left = commit_all(repo, "left")
    repo_git(repo, "switch", "main")
    (repo / "conflict.txt").write_text("right\n")
    right = commit_all(repo, "right")
    home, marker = configured_merge_driver(rig)
    monkeypatch.setenv("HOME", str(home))

    try:
        reader._git_line(
            "d", "merge-tree", "--write-tree", left, right, git_dir=str(repo / ".git")
        )
    except reader.Refusal as refusal:
        assert str(refusal).startswith("unrelated_update_refused: d "), str(refusal)

    assert not marker.exists(), "ambient custom merge driver executed"


def test_unrelated_update_condition_d_rejects_custom_merge_attribute(rig):
    repo, approved, head = unrelated_history(rig, custom_merge_attribute="fixture-driver")
    home, marker = configured_merge_driver(rig)

    result = unrelated_after_update(rig, repo, approved, head, extra_env={"HOME": str(home)})

    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: d custom merge attribute fixture-driver in .gitattributes "
        f"at {head}"
    )
    assert not marker.exists(), "custom merge driver executed before refusal"


def test_unrelated_update_condition_a_requires_both_families_at_one_exact_head(rig):
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    files = [["scripts/tests/test_review_run.py", None]]
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    rig.set_files(files)
    ci9_receipt(rig, "claude-empirical", SONNET, approved, 2, files=files)
    ci9_receipt(rig, "sol", SOL, middle, 2, files=files)

    result = fallback_verbs(rig, sha=head,
        cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})

    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == APPROVED_HEAD_MISSING


def test_unrelated_update_condition_a_rejects_newer_one_family_open_bug(rig):
    repo, approved, buggy_head = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    stale_pair(rig, approved)
    files = [["scripts/tests/test_review_run.py", None]]
    rig.write(
        "claude2/review-run.json",
        tiered(
            "claude-empirical", SONNET, "code", files=files, reviewed_head=buggy_head,
            open_bugs=1, verdict="changes_requested", round=2,
        ),
    )
    result = fallback_verbs(rig, sha=head, cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0].startswith(
        "unrelated_update_refused: a open_bug_without_waiver: "
    )
    assert "claude2/review-run.json" in result.stdout


def test_unrelated_update_condition_a_divergent_clean_receipt_cannot_hide_on_chain_bug(rig):
    repo, approved, buggy_head = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    repo_git(repo, "switch", "-c", "divergent", approved)
    repo_git(repo, "commit", "--allow-empty", "-m", "divergent review head")
    divergent = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "-u", "origin", "divergent")
    repo_git(repo, "switch", "pr")
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    stale_pair(rig, approved)
    files = [["scripts/tests/test_review_run.py", None]]
    rig.write(
        "claude2/review-run.json",
        tiered(
            "claude-empirical", SONNET, "code", files=files, reviewed_head=buggy_head,
            open_bugs=1, verdict="changes_requested", round=2,
        ),
    )
    rig.write(
        "claude3/review-run.json",
        tiered(
            "claude-empirical", SONNET, "code", files=files, reviewed_head=divergent,
            round=3,
        ),
    )

    result = fallback_verbs(rig, sha=head, cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})

    verb_refused(result.gate, "receipt_stale_head")
    assert "claude2/review-run.json" in result.stdout


def test_unrelated_update_condition_a_earlier_clean_receipt_cannot_hide_later_bug(rig):
    repo, approved, earlier_head = unrelated_history(rig)
    buggy_head = advance_unrelated_history(repo)
    head = advance_unrelated_history(repo)
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    stale_pair(rig, approved)
    files = [["scripts/tests/test_review_run.py", None]]
    rig.write(
        "claude2/review-run.json",
        tiered(
            "claude-empirical", SONNET, "code", files=files, reviewed_head=buggy_head,
            open_bugs=1, verdict="changes_requested", round=2,
        ),
    )
    rig.write(
        "claude3/review-run.json",
        tiered(
            "claude-empirical", SONNET, "code", files=files, reviewed_head=earlier_head,
            round=3,
        ),
    )

    result = fallback_verbs(rig, sha=head, cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})

    verb_refused(result.gate, "receipt_stale_head")
    assert "claude2/review-run.json" in result.stdout


def test_unrelated_update_condition_a_unknown_clean_receipt_cannot_hide_on_chain_bug(rig):
    repo, approved, buggy_head = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    stale_pair(rig, approved)
    files = [["scripts/tests/test_review_run.py", None]]
    rig.write(
        "claude2/review-run.json",
        tiered(
            "claude-empirical", SONNET, "code", files=files, reviewed_head=buggy_head,
            open_bugs=1, verdict="changes_requested", round=2,
        ),
    )
    rig.write(
        "claude3/review-run.json",
        tiered(
            "claude-empirical", SONNET, "code", files=files, reviewed_head="d" * 40,
            round=3,
        ),
    )

    result = fallback_verbs(rig, sha=head, cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})

    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0].startswith(
        "unrelated_update_refused: a receipt_head_unresolved: "
    )


@pytest.mark.parametrize("shape", ["base-merge", "pr-edit"])
def test_receipt_recording_a_pr_head_moved_during_the_lane_is_judged_by_the_fallback(
    rig, shape
):
    # `scripts/review run` keeps a lane whose pull request head moved while
    # it ran (an update-branch): the receipt is bound to the reviewed head A
    # and records the moved head as pr_head_after_lane. That record carries
    # nothing: the unrelated-update fallback alone decides whether the
    # receipt covers the head, accepting a head that only merges base changes
    # outside the PR's paths and refusing one with a PR-side edit after A.
    repo, approved, head = unrelated_history(rig, changed_patch=shape == "pr-edit")
    moved = repo_git(repo, "rev-parse", f"{head}^" if shape == "pr-edit" else head)
    assert len(repo_git(repo, "show", "-s", "--format=%P", moved).split()) == 2
    files = [["scripts/tests/test_review_run.py", None]]
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    rig.set_files(files)
    for lane, model in (("claude-empirical", SONNET), ("sol", SOL)):
        ci9_receipt(rig, lane, model, approved, 2, files=files, pr_head_after_lane=moved)
    env = {"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")}
    result = fallback_verbs(rig, sha=head, cwd=repo, extra_env=env)
    if shape == "base-merge":
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert_fallback_eligible(result.gate)
        assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
        assert_unsuffixed(result)
    else:
        verb_refused(result.gate, "receipt_stale_head")
        assert "unrelated_update_refused: b verbatim patch-id differs:" in result.stdout


def test_unrelated_update_condition_b_rejects_a_changed_patch(rig):
    repo, approved, head = unrelated_history(rig, changed_patch=True)
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert "unrelated_update_refused: b verbatim patch-id differs:" in result.stdout


def test_unrelated_update_condition_b_rejects_reindented_reviewed_code(rig):
    repo, approved, head = reindent_side_branch_history(rig)
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0].startswith(
        "unrelated_update_refused: b verbatim patch-id differs:"
    )


def test_unrelated_update_condition_c_carries_1122_overlap_shape_with_identical_pr_diff(rig):
    # Rule (B): the base touches the PR's file away from its hunk; the PR's own
    # diff is byte-identical, so the receipts carry (the old rule refused here).
    repo, approved, head = unrelated_history(rig, overlap=True)
    result = unrelated_after_update(rig, repo, approved, head)
    assert_ci9_acceptance(result, rig, head)


def test_unrelated_update_condition_c_carries_a_line_shift_above_the_pr_hunk(rig):
    # Rule (B)'s hunk proof (#1545's shape): the base inserts a line above the
    # PR's hunk in the PR's own file. The verbatim patch-id ignores hunk line
    # numbers, so (b) holds, and the diffs differ only in the hunk header's
    # start line; the PR's hunk keeps its lines and sits where the base's
    # insertion moved it, so the receipts carry with no new round.
    repo, approved, head = unrelated_history(rig, overlap="shift")
    approved_diff = repo_git(repo, "diff", f"{approved}~1", approved)
    head_diff = repo_git(repo, "diff", repo_git(repo, "merge-base", head, "main"), head)
    assert "@@ -7,7 +7,7 @@" in approved_diff and "@@ -8,7 +8,7 @@" in head_diff
    result = unrelated_after_update(rig, repo, approved, head)
    assert_ci9_acceptance(result, rig, head)
    assert result.stdout.startswith(accepted_line(approved, head))


def test_unrelated_update_condition_c_carries_a_listed_path_neither_side_changed(rig):
    # The byte comparison over the PR's other paths is today's: a path the
    # pull request's file list names but neither side changed (base.txt here)
    # gives two empty diffs, which compare equal, so the line shift carries.
    repo, approved, head = shared_path_history(
        rig,
        LINES20,
        LINES20.replace("line10\n", "line10-pr\n"),
        [rewrite(lambda text: "line00-main\n" + text)],
    )
    files = [["base.txt", None], ["scripts/tests/test_review_run.py", None]]
    result = unrelated_after_update(rig, repo, approved, head, files=files)
    assert_ci9_acceptance(result, rig, head)


def test_unrelated_update_condition_c_refuses_overlap_when_pr_diff_differs_by_one_byte(rig):
    # The refusal half of the old line-shift case: after the same line-shifting
    # base update, the PR edits one byte of its own reviewed line. (b)'s
    # verbatim patch-id sees the edit before rule (B) runs; the hunk proof's
    # body rule is pinned on its own in test_rule_b_proof_refuses_an_edited_pr_hunk.
    repo, approved, head = shared_path_history(
        rig,
        LINES20,
        LINES20.replace("line10\n", "line10-pr\n"),
        [rewrite(lambda text: "line00-main\n" + text)],
        after=lambda text: text.replace("line10-pr\n", "line10-pR\n"),
    )
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0].startswith(
        "unrelated_update_refused: b verbatim patch-id differs:"
    )


def test_unrelated_update_condition_c_carries_two_line_shifting_update_merges(rig):
    # Two successive update merges, each moving the PR's hunk in its shared
    # file (one line, then two more): the hunk proof reads the net shift
    # between the two merge-bases and the receipts carry.
    repo, approved, head = shared_path_history(
        rig,
        LINES20,
        LINES20.replace("line10\n", "line10-pr\n"),
        [
            rewrite(lambda text: "line00-main\n" + text),
            rewrite(
                lambda text: text.replace("line03\n", "line03-main\nline03b-main\nline03c-main\n")
                .replace("line18\n", "line18-main\n")
            ),
        ],
    )
    merge_base = repo_git(repo, "merge-base", head, "main")
    assert "@@ -13 +13 @@" in repo_git(repo, "diff", "-U0", merge_base, head)
    assert len(repo_git(repo, "rev-list", "--merges", f"{approved}..{head}").split()) == 2
    result = unrelated_after_update(rig, repo, approved, head)
    assert_ci9_acceptance(result, rig, head)


def test_unrelated_update_condition_c_refuses_hunks_that_touch(rig):
    # Zero unchanged lines between the PR's hunk and the base's, though the
    # update merge is clean and (b) holds (TOUCHING_BASE): the touch rule refuses.
    repo, approved, head = shared_path_history(
        rig,
        TOUCHING_BASE,
        TOUCHING_BASE.replace("\nP\n", "\nP-pr\n"),
        [rewrite(lambda text: text.replace("\nP\n", "\nP\n" + TOUCHING_INSERT))],
    )
    merge_base = repo_git(repo, "merge-base", head, "main")
    assert "@@ -6,0 +7,3 @@" in repo_git(repo, "diff", "-U0", f"{approved}~1", merge_base)
    parents = repo_git(repo, "show", "-s", "--format=%P", head).split()
    clean = subprocess.run(
        ["git", "merge-tree", "--write-tree", *parents], cwd=repo, capture_output=True, text=True
    )
    assert clean.returncode == 0, clean
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: c base update touches PR path(s): "
        "scripts/tests/test_review_run.py; shared path scripts/tests/test_review_run.py: "
        "the PR's hunk -6,1 and main's hunk -6,0 overlap or touch"
    )


def test_unrelated_update_refuses_hunks_that_overlap(rig):
    # The base edits the PR's own line: the update merge conflicts, and a
    # resolution that keeps the PR's line changes (b)'s patch-id first. The
    # hunk proof's overlap rule is pinned on its own in
    # test_rule_b_proof_refuses_conflicting_hunks.
    reviewed = LINES20.replace("line10\n", "line10-pr\n")
    repo, approved, head = shared_path_history(
        rig,
        LINES20,
        reviewed,
        [rewrite(lambda text: text.replace("line10\n", "line10-main\n"))],
        resolve=lambda repo, target: target.write_text(reviewed),
    )
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0].startswith(
        "unrelated_update_refused: b verbatim patch-id differs:"
    )


def test_unrelated_update_refuses_a_base_hunk_inside_the_context_under_b(rig):
    # Rule (B)'s accepted, fail-closed limit: (b)'s patch-id keeps git's
    # default three context lines, so a base hunk two unchanged lines above
    # the PR's hunk (disjoint by the hunk proof) still refuses, under (b).
    repo, approved, head = shared_path_history(
        rig,
        LINES20,
        LINES20.replace("line10\n", "line10-pr\n"),
        [rewrite(lambda text: text.replace("line07\n", "line07-main\n"))],
    )
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0].startswith(
        "unrelated_update_refused: b verbatim patch-id differs:"
    )


def _rename_shared(repo, target):
    repo_git(repo, "mv", str(target.relative_to(repo)), "scripts/tests/renamed.py")


def _delete_shared(repo, target):
    repo_git(repo, "rm", "-q", str(target.relative_to(repo)))


def _chmod_shared(repo, target):
    target.chmod(0o755)
    repo_git(repo, "update-index", "--chmod=+x", str(target.relative_to(repo)))


def _binary_shared(repo, target):
    target.write_bytes(target.read_bytes() + b"\0binary\n")


def _keep_reviewed_and_binary(repo, target):
    target.write_bytes(LINES20.replace("line10\n", "line10-pr\n").encode() + b"\0binary\n")


SHARED_RESHAPES = {
    # shape: (base step, conflict resolution, the refusal's first line or its prefix)
    "rename": (_rename_shared, None, "unrelated_update_refused: b verbatim patch-id differs:"),
    "delete": (
        _delete_shared,
        lambda repo, target: None,
        "unrelated_update_refused: b verbatim patch-id differs:",
    ),
    "chmod": (
        _chmod_shared,
        None,
        "unrelated_update_refused: c base update touches PR path(s): "
        "scripts/tests/test_review_run.py; shared path scripts/tests/test_review_run.py: "
        "main's diff is not an in-place change of a regular text file (old mode 100644)",
    ),
    "binary": (
        _binary_shared,
        _keep_reviewed_and_binary,
        "unrelated_update_refused: b verbatim patch-id differs:",
    ),
}


@pytest.mark.parametrize("shape", sorted(SHARED_RESHAPES))
def test_unrelated_update_refuses_a_shared_path_the_base_reshapes(rig, shape):
    # The base renames, deletes, chmods or turns binary the PR's file, away
    # from the PR's hunk. Each refuses: a mode change under the hunk proof's
    # grammar, the rest under (b) first, since the PR's change then lands as
    # another file or another kind of patch. The grammar's refusal of each
    # shape git prints is pinned on its own in
    # test_rule_b_grammar_refuses_what_git_prints_for_a_reshaped_path.
    step, resolve, expected = SHARED_RESHAPES[shape]
    repo, approved, head = shared_path_history(
        rig, LINES20, LINES20.replace("line10\n", "line10-pr\n"), [step], resolve=resolve
    )
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    first = result.stdout.splitlines()[0]
    if expected.endswith(":"):
        assert first.startswith(expected), first
    else:
        assert first == expected


def test_unrelated_update_condition_c_refuses_overlap_when_base_changes_a_pr_file_mode(rig):
    repo, approved, head = unrelated_history(rig, overlap="mode")
    # The merge is clean and the patch-id is equal; only the kept mode on the
    # diff's `index` line tells the two path-limited diffs apart.
    head_diff = repo_git(repo, "diff", repo_git(repo, "merge-base", head, "main"), head)
    assert repo_git(repo, "diff", f"{approved}~1", approved).splitlines()[1].endswith(" 100644")
    assert head_diff.splitlines()[1].endswith(" 100755"), head_diff
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: c base update touches PR path(s): "
        "scripts/tests/test_review_run.py; shared path scripts/tests/test_review_run.py: "
        "main's diff is not an in-place change of a regular text file (old mode 100644)"
    )


@pytest.mark.parametrize("shape", ["conflict", "evil"])
def test_unrelated_update_condition_c_refuses_overlap_through_a_bad_update_merge(rig, shape):
    repo, approved, head, bad_merge, head_merge_tree_status = overlap_bad_merge_history(rig, shape)
    actual = repo_git(repo, "rev-parse", f"{bad_merge}^{{tree}}")
    parents = repo_git(repo, "show", "-s", "--format=%P", bad_merge).split()
    merge_tree = subprocess.run(
        ["git", "merge-tree", "--write-tree", *parents], cwd=repo, capture_output=True, text=True
    )
    if shape == "conflict":
        # git merge-tree --write-tree reports the conflict by exiting 1.
        assert head_merge_tree_status == merge_tree.returncode == 1, merge_tree
        problem = "merge-tree reports a conflict"
    else:
        assert merge_tree.returncode == 0, merge_tree
        problem = f"tree {actual} differs from merge-tree {merge_tree.stdout.splitlines()[0]}"
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: c base update touches PR path(s): "
        f"scripts/tests/test_review_run.py; update merge {bad_merge} is not conflict-free: {problem}"
    )


def test_unrelated_update_condition_c_sees_a_renamed_old_path(rig):
    repo, approved, head, files = rename_with_base_edit_history(rig)
    result = unrelated_after_update(rig, repo, approved, head, files=files)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: c base update touches PR path(s): scripts/tests/old_name.py; "
        "shared path scripts/tests/old_name.py: the PR's diff before the update is not an "
        "in-place change of a regular text file (deleted file mode 100644)"
    )


def test_unrelated_update_rejects_a_merge_tree_edit(rig):
    repo, approved, head = unrelated_history(rig, conflict_edit=True)
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0].startswith(
        "unrelated_update_refused: b verbatim patch-id differs:"
    )


def test_unrelated_update_condition_d_rejects_an_off_base_second_parent(rig):
    repo, approved, head, merge, second_parent, base_tip = off_base_second_parent_history(rig)
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        f"unrelated_update_refused: d {merge} second parent {second_parent} "
        f"is not an ancestor of base {base_tip}"
    )


@pytest.mark.parametrize("shape", ["one-parent:pr:reverted", "one-parent:other:reverted", "octopus"])
def test_unrelated_update_condition_d_requires_exactly_two_parents(rig, shape):
    # A single-parent commit carries only when it is empty (rule (A)). Here it
    # changes one byte and a second commit restores it, so (b) and (c) hold
    # and (d) alone refuses the restoring commit; an octopus still refuses.
    repo, approved, head, count = invalid_parent_count_history(rig, shape)
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        f"unrelated_update_refused: d {head} has {count} parent(s), not two"
    )


@pytest.mark.parametrize("which", ["pr", "other"])
def test_unrelated_update_refuses_a_kept_one_byte_single_parent_change(rig, which):
    repo, approved, head, _ = invalid_parent_count_history(rig, f"one-parent:{which}:kept", empty=1)
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0].startswith(
        "unrelated_update_refused: b verbatim patch-id differs:"
    )


@pytest.mark.parametrize(
    ("empty", "update"),
    [
        pytest.param(1, None, id="one-empty-on-approved"),
        pytest.param(2, None, id="two-empty-on-approved"),
        pytest.param(1, "after", id="empty-on-update-merge"),
        pytest.param(1, "before", id="empty-under-update-merge"),
        pytest.param(2, "overlap-after", id="two-empty-on-overlap-merge"),
    ],
)
def test_unrelated_update_condition_d_carries_across_empty_commits(rig, empty, update):
    # Rule (A): an empty single-parent commit (a READY marker) is mechanical.
    if update is None:
        repo, approved, head, _ = invalid_parent_count_history(rig, "empty", empty=empty)
    elif update == "before":
        repo, approved, head = unrelated_history(rig, empty_before=empty)
    else:
        repo, approved, head = unrelated_history(
            rig, overlap=update == "overlap-after", empty_after=empty
        )
    parents = repo_git(repo, "show", "-s", "--format=%P", head).split()
    assert len(parents) == (2 if update == "before" else 1)
    result = unrelated_after_update(rig, repo, approved, head)
    assert_ci9_acceptance(result, rig, head)


def test_unrelated_update_condition_e_rejects_a_skipped_job(rig):
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(rig, repo, approved, head, extra_env={"CI_JOB_CONCLUSION": "skipped"})
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: e workflow run 101 job test conclusion='skipped'"
    )


def pull_reads(rig):
    return [c for c in rig.calls() if c == ["api", "repos/example/repo/pulls/7"]]


# CI-ONE-RUN-PER-HEAD1: condition (e) and the direct path read no READY
# (owner decision 2026-11-23), so neither path reads the timeline or the pull
# request's record for its runs. The READY reader, review_receipts._ready_time,
# is still the train certificate's (L5 and L6 pass ready_window): its grammar
# is pinned below on the reader itself, served by the same gh stub, and each
# path that once read it is shown to read it no more.
READY_PROBE = """
import importlib.util, sys
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("ready_probe_reader", sys.argv[1])
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)
try:
    print(reader._ready_time("example/repo", 7).strftime("%Y-%m-%dT%H:%M:%SZ"))
except reader.Refusal as refusal:
    print(str(refusal))
    raise SystemExit(2)
"""


def ready_time(rig, **env):
    """The train's READY reader on pull request 7 through the gh stub: (exit status, its line)."""
    _, environ = rig.command(extra_env=env)
    result = subprocess.run(
        [sys.executable, "-I", "-c", READY_PROBE, str(rig.script.parent / "review_receipts.py")],
        env=environ, capture_output=True, text=True, timeout=120,
    )
    return result.returncode, result.stdout.strip()


def ready_refusal(reason):
    return 2, "unrelated_update_refused: e " + reason


def test_unrelated_update_condition_e_reads_no_ready_event_and_no_pull_record(rig):
    # A convert_to_draft before the ready event once decided READY; the
    # fallback reads neither now, and judges the head's run whenever it was made.
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(rig, repo, approved, head, extra_env={"GH_CONVERTED": "1"})
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(accepted_line(approved, head))
    assert ready_reads(rig) == []


def test_the_ready_reader_uses_the_latest_ready_event_without_the_pull_read(rig):
    # Grammar (a): a ready_for_review event is the READY time, even after a
    # convert_to_draft, and the pull request's own record is not read.
    assert ready_time(rig, GH_CONVERTED="1") == (0, "2026-10-25T10:00:00Z")
    assert pull_reads(rig) == []


def test_the_ready_reader_reads_a_pr_opened_non_draft_as_ready_from_creation(rig):
    # Grammar (b): no ready_for_review and no convert_to_draft event, and the
    # pull request's record reads non-draft, so it was opened non-draft.
    assert ready_time(rig, GH_NO_READY="1") == (0, "2026-10-25T09:00:00Z")
    assert pull_reads(rig) != []


def test_unrelated_update_condition_e_accepts_a_run_older_than_the_creation_time(rig):
    # The only run (10:01) predates the creation time (10:05), which READY
    # was for a pull request opened non-draft: it certifies the head now.
    env = {"GH_NO_READY": "1", "GH_PULL_CREATED_AT": "2026-10-25T10:05:00Z"}
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(rig, repo, approved, head, extra_env=env)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert_unsuffixed(result)
    assert ready_reads(rig) == []
    assert ready_time(rig, **env) == (0, "2026-10-25T10:05:00Z")


def test_the_ready_reader_refuses_a_draft_opened_pr_without_ready_event(rig):
    assert ready_time(rig, GH_NO_READY="1", GH_PULL_DRAFT="1") == ready_refusal(
        "latest ready_for_review event is missing: the pull request was opened as a draft"
    )


def test_the_ready_reader_refuses_a_converted_pr_never_readied(rig):
    # Opened non-draft, converted to draft, never readied: the creation time
    # is not a READY time it still holds.
    assert ready_time(rig, GH_NO_READY="1", GH_CONVERTED="1") == ready_refusal(
        "latest ready_for_review event is missing: the pull request was converted to draft"
    )
    assert pull_reads(rig) == []


# READY-STALE-CONVERT1: the live record reads non-draft, but the timeline's
# newest convert_to_draft is at or after its newest ready_for_review (GitHub's
# timeline has not yet listed the re-flip's ready event). The visible ready
# event is the previous cycle's, so the READY reader refuses. Only the train
# certificate reads it now; the direct path and the unrelated-update path do not.
def timeline(*events):
    names = {"ready": "ready_for_review", "convert": "convert_to_draft"}
    return json.dumps([{"event": names[kind], "created_at": at} for kind, at in events])


def stale(convert_at, ready_at):
    return (
        "latest ready_for_review event is stale: the pull request was converted to draft at "
        f"{convert_at}, not before its newest ready_for_review at {ready_at}"
    )


STALE_TIMELINE = timeline(("ready", "2026-10-25T10:00:00Z"), ("convert", "2026-10-25T10:30:00Z"))


def test_a_convert_after_the_newest_ready_no_longer_refuses_the_direct_path(rig):
    # The green bound run at 10:05 certifies the head; the stale ready event is
    # the train's refusal only.
    rig.both()
    result = runs_check(rig, extra_env={
        "GH_TIMELINE_EVENTS": STALE_TIMELINE, "GH_RUN_CREATED_AT": "2026-10-25T10:05:00Z",
    })
    verb_ok(result)
    assert ready_reads(rig) == []


def test_a_convert_after_the_newest_ready_no_longer_refuses_the_unrelated_update(rig):
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(rig, repo, approved, head, extra_env={
        "GH_TIMELINE_EVENTS": STALE_TIMELINE, "GH_RUN_CREATED_AT": "2026-10-25T10:05:00Z",
    })
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert ready_reads(rig) == []


def test_the_ready_reader_refuses_a_convert_after_the_newest_ready(rig):
    assert ready_time(rig, GH_TIMELINE_EVENTS=STALE_TIMELINE) == ready_refusal(
        stale("2026-10-25T10:30:00Z", "2026-10-25T10:00:00Z")
    )
    assert pull_reads(rig) == []


@pytest.mark.parametrize("ready_at,convert_at", [
    # The same timestamp text.
    ("2026-10-25T10:00:00Z", "2026-10-25T10:00:00Z"),
    # The same whole second, the convert before the ready below it: compared
    # to the second, as train_pr.py compares, the convert is not before it.
    ("2026-10-25T10:00:00.700Z", "2026-10-25T10:00:00.200Z"),
])
def test_a_ready_and_a_convert_in_the_same_second_refuse(rig, ready_at, convert_at):
    assert ready_time(rig, GH_TIMELINE_EVENTS=timeline(("ready", ready_at), ("convert", convert_at))) == (
        ready_refusal(stale(convert_at, ready_at))
    )


def test_the_newest_of_several_cycles_decides_the_stale_check(rig):
    # Two complete cycles, then a third convert the timeline lists before its ready.
    events = timeline(
        ("convert", "2026-10-25T09:00:00Z"), ("ready", "2026-10-25T09:10:00Z"),
        ("convert", "2026-10-25T09:20:00Z"), ("ready", "2026-10-25T10:00:00Z"),
        ("convert", "2026-10-25T10:01:00Z"),
    )
    assert ready_time(rig, GH_TIMELINE_EVENTS=events) == ready_refusal(
        stale("2026-10-25T10:01:00Z", "2026-10-25T10:00:00Z")
    )


def test_a_convert_before_the_newest_ready_still_merges_on_the_direct_path(rig):
    rig.both()
    events = timeline(("convert", "2026-10-25T09:30:00Z"), ("ready", "2026-10-25T10:00:00Z"))
    verb_ok(runs_check(rig, extra_env={"GH_TIMELINE_EVENTS": events}))
    assert ready_time(rig, GH_TIMELINE_EVENTS=events) == (0, "2026-10-25T10:00:00Z")


def test_a_convert_one_second_before_the_newest_ready_still_merges(rig):
    rig.both()
    events = timeline(("convert", "2026-10-25T09:59:59.900Z"), ("ready", "2026-10-25T10:00:00Z"))
    verb_ok(runs_check(rig, extra_env={"GH_TIMELINE_EVENTS": events}))
    assert ready_time(rig, GH_TIMELINE_EVENTS=events) == (0, "2026-10-25T10:00:00Z")


@pytest.mark.parametrize("value,reason", [
    (None, "convert_to_draft.created_at is missing"),
    ("yesterday", "convert_to_draft.created_at is not an ISO timestamp: 'yesterday'"),
])
def test_a_malformed_convert_time_beside_a_ready_event_refuses(rig, value, reason):
    # Parsing a convert_to_draft created_at is a read the stale check adds
    # when a ready_for_review event exists; a bad one refuses under (e).
    events = [{"event": "convert_to_draft", "created_at": value},
              {"event": "ready_for_review", "created_at": "2026-10-25T10:00:00Z"}]
    assert ready_time(rig, GH_TIMELINE_EVENTS=json.dumps(events)) == ready_refusal(reason)


def ready_reads(rig):
    """The timeline and pull record reads, in order, as "timeline" or "pull"."""
    reads = []
    for call in rig.calls():
        if any("/timeline?" in arg for arg in call):
            reads.append("timeline")
        elif call == ["api", "repos/example/repo/pulls/7"]:
            reads.append("pull")
    return reads


# The READY reader reads the timeline, then the pull record, then the
# timeline again; the flip lands after its first pull record read.
LATE_FLIP = {"GH_NO_READY": "1", "GH_LATE_FLIP_AFTER_PULL": "1"}


def test_the_ready_reader_rereads_the_timeline_after_the_pull_read(rig):
    # A draft-to-ready cycle lands between a timeline read and the pull read:
    # the record reads non-draft, but the creation time is no longer READY.
    # The timeline read after the record sees the cycle, so READY is its
    # ready_for_review (10:03).
    assert ready_time(rig, **LATE_FLIP, GH_LATE_FLIP="convert,ready") == (0, "2026-10-25T10:03:00Z")
    assert ready_reads(rig) == ["timeline", "pull", "timeline"]


def test_the_ready_reader_refuses_a_conversion_after_the_first_timeline_read(rig):
    assert ready_time(rig, **LATE_FLIP, GH_LATE_FLIP="convert") == ready_refusal(
        "latest ready_for_review event is missing: the pull request was converted to draft"
    )


def test_the_ready_reader_refuses_a_failed_pull_read(rig):
    status, line = ready_time(rig, GH_NO_READY="1", GH_PULL_STATUS="1")
    assert status == 2, line
    assert line.startswith("unrelated_update_refused: e gh api repos/example/repo/pulls/7 exited 1: "), line


@pytest.mark.parametrize(
    ("pull", "reason"),
    [
        ("not json", "gh api repos/example/repo/pulls/7 returned unparseable JSON: "),
        ('{"number": 8, "draft": false, "created_at": "2026-10-25T09:00:00Z"}',
         "gh api repos/example/repo/pulls/7 did not return pull request 7"),
        ('{"number": 7, "created_at": "2026-10-25T09:00:00Z"}',
         "pull request draft flag is missing"),
        ('{"number": 7, "draft": null, "created_at": "2026-10-25T09:00:00Z"}',
         "pull request draft flag is missing"),
        ('{"number": 7, "draft": false}', "pull_request.created_at is missing"),
        ('{"number": 7, "draft": false, "created_at": "2026-10-25T09:00:00"}',
         "pull_request.created_at has no timezone: "),
    ],
)
def test_the_ready_reader_refuses_a_malformed_pull_record(rig, pull, reason):
    status, line = ready_time(rig, GH_NO_READY="1", GH_PULL_JSON=pull)
    assert status == 2, line
    assert line.startswith("unrelated_update_refused: e " + reason), line


def test_unrelated_update_condition_e_requires_a_run(rig):
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(rig, repo, approved, head, extra_env={"GH_NO_RUNS": "1"})
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        f"unrelated_update_refused: e no workflow run on {head}"
    )


def test_unrelated_update_condition_e_accepts_its_only_green_run_created_before_ready(rig):
    # A1 through the fallback: the only run (09:59) is older than READY (10:00).
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(
        rig,
        repo,
        approved,
        head,
        extra_env={"GH_RUN_CREATED_AT": "2026-10-25T09:59:00Z"},
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert_unsuffixed(result)


def test_unrelated_update_condition_e_requires_jobs(rig):
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(rig, repo, approved, head, extra_env={"GH_NO_JOBS": "1"})
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: e workflow run 101 has no jobs"
    )


def test_unrelated_update_condition_e_requires_run_head_equality(rig):
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(
        rig, repo, approved, head, extra_env={"GH_RUN_HEAD": "f" * 40}
    )
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        f"unrelated_update_refused: e workflow run 101 names head {'f' * 40!r}"
    )


def test_unrelated_update_condition_e_requires_every_run_success(rig):
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(
        rig, repo, approved, head, extra_env={"GH_TWO_RUNS": "1"}
    )
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: e workflow run 102 "
        "status='completed' conclusion='failure'"
    )


def test_unrelated_update_condition_e_requires_every_job_success(rig):
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(
        rig, repo, approved, head, extra_env={"GH_TWO_JOBS": "1"}
    )
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: e workflow run 101 job other conclusion='skipped'"
    )


def test_unrelated_update_condition_e_requires_a_run_from_each_workflow_the_paths_select(rig):
    # The head's paths select CI (pull_request paths scripts/**); its one green
    # post-READY run is from no workflow file, so CI never ran on the head.
    repo, approved, head = unrelated_history(rig, long_suite="pull-request")
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        f"unrelated_update_refused: e workflow CI has no run on {head}"
    )


def test_unrelated_update_condition_e_accepts_a_run_from_each_workflow_the_paths_select(rig):
    repo, approved, head = unrelated_history(rig, long_suite="pull-request")
    result = unrelated_after_update(
        rig, repo, approved, head, extra_env={"GH_RUN_PATH": ".github/workflows/ci.yml"}
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert_unsuffixed(result)


# MERGE-GATE-PATHS-IGNORE1: the merge gate reads on.pull_request.paths-ignore.
# A workflow is dropped by it only when the pull request changes at least one
# path and every changed path, each rename's previous name included, matches
# some pattern under ignore_match; anything it cannot read exactly refuses.


def test_paths_ignore_end_to_end_requires_the_workflow_when_a_path_is_not_ignored(rig):
    # The PR file is scripts/tests/test_review_run.py, outside docs/** and **/*.md:
    # the gate no longer refuses workflow_paths_unreadable, and CI's run is required.
    repo, approved, head = unrelated_history(rig, long_suite="pull-request-ignore")
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert "workflow_paths_unreadable" not in result.stdout, result.stdout
    assert result.stdout.splitlines()[0] == (
        f"unrelated_update_refused: e workflow CI has no run on {head}"
    )


def test_paths_ignore_end_to_end_accepts_the_required_workflows_run(rig):
    repo, approved, head = unrelated_history(rig, long_suite="pull-request-ignore")
    result = unrelated_after_update(
        rig, repo, approved, head, extra_env={"GH_RUN_PATH": ".github/workflows/ci.yml"}
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert_unsuffixed(result)


def test_paths_ignore_end_to_end_accepts_e_without_a_run_of_a_workflow_every_path_ignores(rig):
    # Every PR file is under scripts/**, which CI ignores: GitHub never starts CI,
    # so (e) accepts on the head's one green run, which is not CI's.
    repo, approved, head = unrelated_history(rig, long_suite="pull-request-ignore-all")
    result = unrelated_after_update(rig, repo, approved, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert_unsuffixed(result)


def paths_ignore_repo(tmp_path, trigger):
    """(git dir, head) of a repository whose one workflow, CI, has `trigger`'s lines under `on.pull_request`."""
    repo = tmp_path / "paths-ignore"
    repo.mkdir()
    repo_git(repo, "init", "-b", "main")
    repo_git(repo, "config", "user.name", "Paths Ignore Fixture")
    repo_git(repo, "config", "user.email", "paths-ignore@example.invalid")
    body = "".join("    %s\n" % line for line in trigger.split("\n"))
    workflow = repo / ".github" / "workflows" / "ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(
        "name: CI\non:\n  pull_request:\n" + body + "jobs: {a: {runs-on: x, steps: [{run: 'true'}]}}\n"
    )
    head = commit_all(repo, "workflow")
    return str(repo / ".git"), head


CI_SELECTED = {".github/workflows/ci.yml": "CI"}


@pytest.mark.parametrize(
    ("trigger", "paths", "base", "expected"),
    [
        # One changed path is not ignored: GitHub runs the workflow.
        pytest.param("paths-ignore: ['docs/**']", ["docs/a.md", "src/app.py"], "main", CI_SELECTED,
                     id="one-path-not-ignored"),
        pytest.param("paths-ignore: ['docs/**']", ["src/app.py", "docs/a.md"], "main", CI_SELECTED,
                     id="one-path-not-ignored-first"),
        # Every changed path is ignored, by one pattern or another: GitHub skips it.
        pytest.param("paths-ignore: ['docs/**']", ["docs/a.md", "docs/b/c.md"], "main", {},
                     id="every-path-ignored"),
        pytest.param("paths-ignore: ['docs/**', '**/*.md']", ["docs/a.txt", "README.md"], "main", {},
                     id="every-path-ignored-two-patterns"),
        # An empty changed-path list selects: no path proves GitHub skipped it.
        pytest.param("paths-ignore: ['docs/**']", [], "main", CI_SELECTED, id="empty-path-list"),
        # A trailing `/**` needs at least one segment: `docs/**` does not match a file named `docs`.
        pytest.param("paths-ignore: ['docs/**']", ["docs"], "main", CI_SELECTED, id="trailing-needs-a-segment"),
        pytest.param("paths-ignore: ['docs/**']", ["docs/a.md"], "main", {}, id="trailing-one-segment"),
        # `**` alone matches every path; a leading `**/` still matches zero segments.
        pytest.param("paths-ignore: ['**']", ["docs", "a/b/c"], "main", {}, id="double-star-alone"),
        pytest.param("paths-ignore: ['**/README.md']", ["README.md", "a/README.md"], "main", {},
                     id="leading-double-star-zero-segments"),
        # `*` stays inside one segment.
        pytest.param("paths-ignore: ['docs/*']", ["docs/a/b.md"], "main", CI_SELECTED, id="star-one-segment"),
        # Branches still decide alongside paths-ignore.
        pytest.param("branches: [main]\npaths-ignore: ['docs/**']", ["src/app.py"], "main", CI_SELECTED,
                     id="branches-admit-base"),
        pytest.param("branches: [main]\npaths-ignore: ['docs/**']", ["src/app.py"], "dev", {},
                     id="branches-refuse-base"),
        pytest.param("branches-ignore: [dev]\npaths-ignore: ['docs/**']", ["src/app.py"], "dev", {},
                     id="branches-ignore-base"),
        pytest.param("types: [closed]\npaths-ignore: ['docs/**']", ["src/app.py"], "main", {},
                     id="types-not-pre-merge"),
    ],
)
def test_paths_ignore_selection(tmp_path, reader, trigger, paths, base, expected):
    git_dir, head = paths_ignore_repo(tmp_path, trigger)
    assert reader.expected_workflows(git_dir, head, paths, base) == expected


def test_paths_ignore_reads_a_renames_previous_name(tmp_path, reader):
    # src/a.py renamed to docs/a.md: the new name is ignored, the previous one is
    # not, so GitHub runs CI. The gate's path list is pr_file_paths', which holds both.
    paths = reader.pr_file_paths(b'["docs/a.md", "src/a.py"]\n', 1)
    assert paths == ["src/a.py", "docs/a.md"]
    git_dir, head = paths_ignore_repo(tmp_path, "paths-ignore: ['docs/**']")
    assert reader.expected_workflows(git_dir, head, paths, "main") == CI_SELECTED


def test_ignore_match_reads_a_trailing_double_star_as_one_or_more_segments(reader):
    assert not reader.ignore_match("docs/**", "docs")
    assert reader.ignore_match("docs/**", "docs/a")
    assert reader.ignore_match("docs/**", "docs/a/b")
    assert reader.ignore_match("a/**/**", "a/b")
    assert not reader.ignore_match("a/**/**", "a")
    assert reader.ignore_match("**", "docs")
    assert reader.ignore_match("**/README.md", "README.md")
    assert reader.ignore_match("docs/**/x.md", "docs/x.md")
    # pattern_match itself is unchanged: its trailing `**` still matches zero segments.
    assert reader.pattern_match("docs/**", "docs")


@pytest.mark.parametrize(
    ("trigger", "why"),
    [
        # Out of the shared grammar (_path_filter_readable).
        pytest.param("paths-ignore: ['**.md']", "paths-ignore pattern '**.md' is outside the paths-ignore grammar",
                     id="double-star-in-segment"),
        pytest.param("paths-ignore: ['!docs/**']", "paths-ignore pattern '!docs/**' is outside", id="negation"),
        pytest.param("paths-ignore: ['docs/a+b.md']", "paths-ignore pattern 'docs/a+b.md' is outside", id="plus"),
        pytest.param("paths-ignore: ['docs//a.md']", "paths-ignore pattern 'docs//a.md' is outside",
                     id="empty-segment"),
        # Out of the stricter ignore grammar: ? [ ] { } and whitespace.
        pytest.param("paths-ignore: ['docs/?.md']", "paths-ignore pattern 'docs/?.md' is outside", id="question"),
        pytest.param("paths-ignore: ['docs/[ab].md']", "paths-ignore pattern 'docs/[ab].md' is outside",
                     id="bracket"),
        pytest.param("paths-ignore: ['docs/]a.md']", "paths-ignore pattern 'docs/]a.md' is outside",
                     id="close-bracket"),
        pytest.param("paths-ignore: ['docs/{a,b}.md']", "paths-ignore pattern 'docs/{a,b}.md' is outside",
                     id="brace"),
        pytest.param("paths-ignore: ['docs/a b.md']", "paths-ignore pattern 'docs/a b.md' is outside",
                     id="space"),
        pytest.param("paths-ignore: [\"docs/a\\tb.md\"]", "paths-ignore pattern 'docs/a\\tb.md' is outside",
                     id="tab"),
        # One out-of-grammar pattern among readable ones still refuses.
        pytest.param("paths-ignore: ['docs/**', 'docs/?.md']", "paths-ignore pattern 'docs/?.md' is outside",
                     id="one-of-several"),
        # GitHub forbids `paths` with `paths-ignore`.
        pytest.param("paths: ['src/**']\npaths-ignore: ['docs/**']",
                     "`on.pull_request` has both `paths` and `paths-ignore`", id="paths-and-paths-ignore"),
        # Not a non-empty list of strings (_filter_list).
        pytest.param("paths-ignore: 'docs/**'", "`on.pull_request.paths-ignore` is not a non-empty list of strings",
                     id="string"),
        pytest.param("paths-ignore: []", "`on.pull_request.paths-ignore` is not a non-empty list of strings",
                     id="empty-list"),
        pytest.param("paths-ignore: ['docs/**', 7]",
                     "`on.pull_request.paths-ignore` is not a non-empty list of strings", id="non-string"),
        pytest.param("paths-ignore:", "`on.pull_request.paths-ignore` is not a non-empty list of strings",
                     id="null"),
        # A branch filter that refuses the base still reads paths-ignore first.
        pytest.param("branches: [other]\npaths-ignore: ['docs/?.md']", "paths-ignore pattern 'docs/?.md' is outside",
                     id="read-before-branches-decide"),
    ],
)
def test_paths_ignore_outside_the_grammar_refuses(tmp_path, reader, trigger, why):
    git_dir, head = paths_ignore_repo(tmp_path, trigger)
    with pytest.raises(reader.Refusal) as refusal:
        reader.expected_workflows(git_dir, head, ["docs/a.md"], "main")
    text = str(refusal.value)
    assert text.startswith("workflow_paths_unreadable: .github/workflows/ci.yml ("), text
    assert why in text, text


@pytest.mark.parametrize(
    ("round_number", "bugs", "verdict", "waived", "expected"),
    [
        pytest.param(3, 0, "approved", False, None, id="3.1-clean-r3"),
        pytest.param(3, 1, "changes_requested", False, "open_bug", id="3.1-bug-r3"),
        pytest.param(2, 1, "changes_requested", False, "open_bug", id="3.1-bug-duplicate-r2"),
        pytest.param(1, 1, "changes_requested", False, "open_bug", id="3.1-bug-lower-r1"),
        pytest.param(2, 0, "approved", False, "duplicate", id="3.1-clean-duplicate-r2"),
        pytest.param(1, 0, "approved", False, "nonmonotonic", id="3.1-clean-lower-r1"),
        pytest.param(3, 1, "changes_requested", True, None, id="3.1-waived-bug"),
    ],
)
def test_ci9_on_chain_later_receipts(
    rig, round_number, bugs, verdict, waived, expected
):
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, approved)
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        middle,
        round_number,
        bugs=bugs,
        verdict=verdict,
        name=f"chain-r{round_number}-{bugs}/review-run.json",
    )
    result = ci9_result(rig, repo, head, body=WAIVER_BODY if waived else "ok")
    if expected is None:
        assert_ci9_acceptance(result, rig, head)
    elif expected == "open_bug":
        assert_ci9_refusal(
            result,
            rig,
            f"unrelated_update_refused: a open_bug_without_waiver: {path}",
        )
    elif expected == "duplicate":
        baseline = (rig.store / "pr-7-claude-empirical-r2/review-run.json").resolve()
        duplicate_paths = ",".join(sorted((str(baseline), str(path))))
        assert_ci9_refusal(
            result,
            rig,
            "unrelated_update_refused: a receipt_round_duplicate: "
            f"lane=claude-empirical round=2 paths={duplicate_paths}",
        )
    else:
        baseline = (rig.store / "pr-7-claude-empirical-r2/review-run.json").resolve()
        assert_ci9_refusal(
            result,
            rig,
            "unrelated_update_refused: a receipt_round_nonmonotonic: "
            f"lane=claude-empirical earlier={baseline}:2 later={path}:1",
        )


@pytest.mark.parametrize(
    ("located_cells", "expected"),
    [
        pytest.param([("docs/elsewhere.md", 3, "nit")], None, id="nit-only"),
        pytest.param(
            [("docs/elsewhere.md", 3, "nit"), ("scripts/tests/test_review_run.py", 1, "block")],
            "open_bug",
            id="nit-and-block",
        ),
        pytest.param([], "contradictory", id="no-finding"),
    ],
)
def test_ci9_on_chain_nit_only_change_request(rig, located_cells, expected):
    """Condition (a) reads an on-chain change request as the direct gate does: all
    nits is no open BUG, a block beside them is one, and no finding refuses."""
    findings = [finding(file, line, cell) for file, line, cell in located_cells]
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, approved)
    cells = {name: sum(1 for entry in findings if entry["cell"] == name) for name in ("block", "harden", "nit")}
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        middle,
        3,
        bugs=cells["block"],
        verdict="changes_requested",
        name="chain-r3-nits/review-run.json",
        severity_rubric="v2",
        findings=findings,
        cells=cells,
        hardened_carried=[],
    )
    result = ci9_result(rig, repo, head)
    if expected is None:
        assert_ci9_acceptance(result, rig, head)
    elif expected == "open_bug":
        assert_ci9_refusal(
            result, rig, f"unrelated_update_refused: a open_bug_without_waiver: {path}"
        )
    else:
        assert_ci9_refusal(
            result,
            rig,
            f"unrelated_update_refused: a receipt_contradictory: {path} "
            "(changes_requested with no block, harden or nit finding)",
        )


def test_ci9_unmarked_clean_round_does_not_supersede_on_chain_bug(rig):
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, approved)
    bug = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        middle,
        3,
        bugs=1,
        verdict="changes_requested",
        name="chain-bug/review-run.json",
    )
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        head,
        4,
        marker=False,
        name="head-clean-unmarked/review-run.json",
    )
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    # Condition (a) directly: like the ordinary gate, only a later clean
    # same-lane round clears an on-chain BUG (M47, M65, M70); an unmarked one
    # does not.
    state = json.dumps(rig.state()).encode()
    files = rig.dir / "ci9-files.jsonl"
    files.write_text('["scripts/tests/test_review_run.py", null]\n')
    result = reader_cli(
        rig,
        "unrelated",
        head,
        str(rig.store),
        "7",
        "--files",
        str(files),
        "--owner",
        "example",
        "--repo",
        "repo",
        stdin=state,
        env_update={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")},
    )
    assert result.returncode == 2
    assert result.stdout.decode().splitlines()[0] == (
        f"unrelated_update_refused: a open_bug_without_waiver: {bug}"
    )
    assert rig.merges() == []


def test_ci9_harden_only_changes_requested_round_does_not_supersede_on_chain_bug(rig):
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, approved)
    bug = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        middle,
        3,
        bugs=1,
        verdict="changes_requested",
        name="chain-bug/review-run.json",
    )
    harden = finding("scripts/tests/test_review_run.py", 2, "harden")
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        head,
        4,
        verdict="changes_requested",
        name="head-harden-only/review-run.json",
        severity_rubric="v2",
        findings=[harden],
        cells={"block": 0, "harden": 1, "nit": 0},
        hardened_carried=[],
    )
    rig.set_pr(
        head=head,
        base_oid=repo_git(repo, "rev-parse", "main"),
        body=hl("scripts/tests/test_review_run.py", 2),
    )
    # Only an approved round r+1 supersedes a round-r BUG: a changes_requested
    # round with no block finding still leaves the earlier BUG open.
    state = json.dumps(rig.state()).encode()
    files = rig.dir / "ci9-files.jsonl"
    files.write_text('["scripts/tests/test_review_run.py", null]\n')
    result = reader_cli(
        rig,
        "unrelated",
        head,
        str(rig.store),
        "7",
        "--files",
        str(files),
        "--owner",
        "example",
        "--repo",
        "repo",
        stdin=state,
        env_update={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")},
    )
    assert result.returncode == 2, result.stdout.decode()
    assert result.stdout.decode().splitlines()[0] == (
        f"unrelated_update_refused: a open_bug_without_waiver: {bug}"
    )
    assert rig.merges() == []


@pytest.mark.parametrize(
    ("round_value", "bugs", "verdict", "lane", "model", "marker", "unavailable", "expected"),
    [
        pytest.param(3, 1, "changes_requested", "claude-empirical", SONNET, True, False, "bug", id="3.2-different-bug"),
        pytest.param(3, 0, "approved", "claude-empirical", SONNET, True, False, None, id="3.2-different-clean"),
        pytest.param(1, 1, "changes_requested", "claude-empirical", SONNET, True, False, None, id="3.2-predating-bug"),
        pytest.param(1, 1, "changes_requested", "codex", CODEX, True, False, "bug", id="3.2-lane-without-A"),
        pytest.param(DROP, 1, "changes_requested", "claude-empirical", SONNET, True, False, "bug", id="3.2-unknown-bug"),
        pytest.param(DROP, 0, "approved", "claude-empirical", SONNET, True, False, "unknown", id="3.2-unknown-clean"),
        pytest.param(3, 0, "approved", "claude-empirical", SONNET, True, True, "unresolved", id="3.2-unavailable-clean"),
        pytest.param(1, 1, "changes_requested", "claude-empirical", SONNET, True, True, None, id="3.2-unavailable-predating"),
        pytest.param(1, 1, "changes_requested", "claude-empirical", SONNET, False, False, "bug", id="amendment-unmarked-lower-bug"),
    ],
)
def test_ci9_off_chain_different_code_receipts(
    rig, round_value, bugs, verdict, lane, model, marker, unavailable, expected
):
    repo, approved, head = unrelated_history(rig)
    stale_pair(rig, approved)
    side = "f" * 40 if unavailable else push_side_head(repo, approved, "different")
    shown_round = 9 if round_value is DROP else round_value
    path = ci9_receipt(
        rig,
        lane,
        model,
        side,
        shown_round,
        round_value=round_value,
        bugs=bugs,
        verdict=verdict,
        marker=marker,
        name=f"offchain-{lane}-{shown_round}/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    if expected is None:
        assert_ci9_acceptance(result, rig, head)
    elif expected == "bug":
        assert_ci9_refusal(
            result,
            rig,
            f"unrelated_update_refused: a open_bug_without_waiver: {path}",
        )
    elif expected == "unknown":
        assert_ci9_refusal(
            result,
            rig,
            f"unrelated_update_refused: a receipt_round_unknown: {path}",
        )
    else:
        assert_ci9_refusal(
            result,
            rig,
            f"unrelated_update_refused: a receipt_head_unresolved: {path} reviewed_head={side}",
        )


def test_ci9_deduplicates_off_chain_fetches_per_proof_but_not_across_reads(rig):
    repo, approved, head = unrelated_history(rig)
    side = push_side_head(repo, approved, "different")
    stale_pair(rig, approved)
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        side,
        3,
        name="same-head-claude/review-run.json",
    )
    ci9_receipt(
        rig,
        "codex",
        CODEX,
        side,
        1,
        name="same-head-codex/review-run.json",
    )

    result = ci9_result(rig, repo, head)

    assert_ci9_acceptance(result, rig, head)
    # A second read of the same state is a proof of its own.
    assert_ci9_acceptance(ci9_result(rig, repo, head), rig, head)
    receipt_fetches = [
        call for call in rig.git_fetches() if any(f"+{side}:" in argument for argument in call)
    ]
    assert len(receipt_fetches) == 2, receipt_fetches


@pytest.mark.parametrize("kind", ["empty", "recreated"])
@pytest.mark.parametrize(
    ("round_number", "bugs", "verdict", "expected"),
    [
        pytest.param(3, 1, "changes_requested", "bug", id="later-bug"),
        pytest.param(3, 0, "approved", None, id="later-clean"),
        pytest.param(1, 1, "changes_requested", None, id="predating-bug"),
    ],
)
def test_ci9_off_chain_equal_tree_receipts(
    rig, kind, round_number, bugs, verdict, expected
):
    repo, approved, head = unrelated_history(rig)
    stale_pair(rig, approved)
    side = push_side_head(repo, approved, kind)
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        side,
        round_number,
        bugs=bugs,
        verdict=verdict,
        name=f"{kind}-r{round_number}-{bugs}/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    if expected is None:
        assert_ci9_acceptance(result, rig, head)
    else:
        assert_ci9_refusal(
            result,
            rig,
            f"unrelated_update_refused: a open_bug_without_waiver: {path}",
        )


def test_ci9_equal_tree_bug_is_not_cleared_by_another_clean_head(rig):
    repo, approved, head = unrelated_history(rig)
    stale_pair(rig, approved)
    first = push_side_head(repo, approved, "empty")
    second = push_side_head(repo, approved, "recreated")
    bug = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        first,
        3,
        bugs=1,
        verdict="changes_requested",
        name="equal-tree-bug/review-run.json",
    )
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        second,
        4,
        name="equal-tree-clean/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: a open_bug_without_waiver: {bug}",
    )


@pytest.mark.parametrize(
    ("round_number", "bugs", "verdict", "expected"),
    [
        pytest.param(3, 1, "changes_requested", "bug", id="3.6-rebased-bug"),
        pytest.param(3, 0, "approved", None, id="3.6-rebased-clean"),
        pytest.param(1, 1, "changes_requested", None, id="3.6-rebased-predating"),
    ],
)
def test_ci9_rebased_q_receipts(rig, round_number, bugs, verdict, expected):
    repo, approved, q_head, head = rebased_q_history(rig)
    stale_pair(rig, approved)
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        q_head,
        round_number,
        bugs=bugs,
        verdict=verdict,
        name=f"rebased-q-r{round_number}-{bugs}/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    if expected is None:
        assert_ci9_acceptance(result, rig, head)
    else:
        assert_ci9_refusal(
            result,
            rig,
            f"unrelated_update_refused: a open_bug_without_waiver: {path}",
        )


def test_ci9_evil_merge_is_caught_only_by_tree_reconstruction(rig):
    repo, approved, evil, head = evil_merge_history(rig)
    result = unrelated_after_update(rig, repo, approved, head, files=[["pr.txt", None]])
    actual = repo_git(repo, "rev-parse", f"{evil}^{{tree}}")
    parents = repo_git(repo, "show", "-s", "--format=%P", evil).split()
    expected = repo_git(repo, "merge-tree", "--write-tree", parents[0], parents[1]).splitlines()[0]
    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: d {evil} tree {actual} differs from merge-tree {expected}",
    )


def test_ci9_two_main_merges_collect_every_chain_tree(rig):
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, approved)
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        middle,
        3,
        name="middle-clean/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    assert_ci9_acceptance(result, rig, head)


def test_ci9_intervening_tree_receipt_gets_counted_digest_checks(rig):
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, approved)
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        middle,
        3,
        changed_files_sha256="0" * 64,
        name="middle-bad-digest/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    assert_ci9_refusal(
        result,
        rig,
        "unrelated_update_refused: a receipt_changed_files_mismatch: "
        f"{path} changed_files_sha256={'0' * 64!r}, the pull request's files hash to "
        f"{digest(['scripts/tests/test_review_run.py'])}",
    )


def test_ci9_off_chain_equal_intervening_tree_gets_counted_digest_checks(rig):
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    repo_git(repo, "switch", "-c", "side-middle-empty", middle)
    repo_git(repo, "commit", "--allow-empty", "-m", "off-chain copy of intervening tree")
    equal_middle = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "-u", "origin", "side-middle-empty")
    repo_git(repo, "switch", "pr")
    stale_pair(rig, approved)
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        equal_middle,
        3,
        changed_files_sha256="0" * 64,
        name="equal-middle-bad-digest/review-run.json",
    )

    result = ci9_result(rig, repo, head)

    assert_ci9_refusal(
        result,
        rig,
        "unrelated_update_refused: a receipt_changed_files_mismatch: "
        f"{path} changed_files_sha256={'0' * 64!r}, the pull request's files hash to "
        f"{digest(['scripts/tests/test_review_run.py'])}",
    )


def test_ci9_intervening_harden_finding_requires_its_hardening_line(rig):
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, approved)
    harden = finding(
        "scripts/review_receipts.py",
        1972,
        "harden",
        description="the intervening receipt needs explicit hardening",
    )
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        middle,
        3,
        verdict="changes_requested",
        severity_rubric="v2",
        findings=[harden],
        cells={"block": 0, "harden": 1, "nit": 0},
        hardened_carried=[],
        name="pr-7-claude-empirical-r3/review-run.json",
    )

    refused_result = ci9_result(rig, repo, head)
    assert_ci9_refusal(
        refused_result,
        rig,
        f"harden_without_hardening_line: {path} scripts/review_receipts.py:1972 — "
        "the intervening receipt needs explicit hardening [raised claude-empirical r3] "
        "(a hardening line reads: "
        "Hardening: <repo-relative-path>:<line> — <ticket>[ (alias <ALIAS>)]; "
        "a carried finding needs none once a settle command of its lane names it fixed; a blind round confirms no fix)",
    )

    accepted = ci9_result(
        rig,
        repo,
        head,
        body=hl("scripts/review_receipts.py", 1972),
    )
    assert_ci9_acceptance(accepted, rig, head)


def test_ci9_intervening_lower_clean_round_refuses_nonmonotonic(rig):
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, approved)
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        middle,
        1,
        name="middle-lower/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    baseline = (rig.store / "pr-7-claude-empirical-r2/review-run.json").resolve()
    assert_ci9_refusal(
        result,
        rig,
        "unrelated_update_refused: a receipt_round_nonmonotonic: "
        f"lane=claude-empirical earlier={baseline}:2 later={path}:1",
    )


def test_ci9_off_chain_clean_does_not_clear_an_on_chain_bug(rig):
    repo, approved, middle = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    side = push_side_head(repo, approved, "different")
    stale_pair(rig, approved)
    bug = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        middle,
        3,
        bugs=1,
        verdict="changes_requested",
        name="middle-bug/review-run.json",
    )
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        side,
        4,
        name="different-clean/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: a open_bug_without_waiver: {bug}",
    )


def test_ci9_later_clean_receipt_at_A_clears_earlier_same_lane_bug(rig):
    repo, approved, head = unrelated_history(rig)
    side = push_side_head(repo, approved, "different")
    stale_pair(rig, approved)
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        side,
        3,
        bugs=1,
        verdict="changes_requested",
        name="earlier-offchain-bug/review-run.json",
    )
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        approved,
        4,
        name="later-at-A-clean/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    assert_ci9_acceptance(result, rig, head)


def test_ci9_sol_and_direct_codex_same_round_are_separate_lanes(rig):
    repo, approved, head = unrelated_history(rig)
    side = push_side_head(repo, approved, "different")
    stale_pair(rig, approved)
    ci9_receipt(rig, "sol", SOL, side, 3, name="pr-7-sol-r3/review-run.json")
    ci9_receipt(rig, "codex", CODEX, side, 3, name="pr-7-codex-r3/review-run.json")
    result = ci9_result(rig, repo, head)
    assert_ci9_acceptance(result, rig, head)


def test_ci9_sol_fallback_directory_lane_does_not_supersede_direct_codex_bug(rig):
    repo, approved, head = unrelated_history(rig)
    side = push_side_head(repo, approved, "different")
    files = [["scripts/tests/test_review_run.py", None]]
    rig.set_files(files)
    ci9_receipt(rig, "claude-empirical", SONNET, approved, 3, files=files)
    ci9_receipt(
        rig,
        "codex",
        CODEX,
        approved,
        3,
        files=files,
        directory_lane="sol",
        name="pr-7-sol-r3/review-run.json",
    )
    bug = ci9_receipt(
        rig,
        "codex",
        CODEX,
        side,
        1,
        files=files,
        bugs=1,
        verdict="changes_requested",
        name="pr-7-codex-r1/review-run.json",
    )

    result = ci9_result(rig, repo, head)

    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: a open_bug_without_waiver: {bug}",
    )


def test_ci9_unmarked_sol_fallback_bug_uses_sol_directory_lane_and_counts(rig):
    repo, approved, head = unrelated_history(rig)
    side = push_side_head(repo, approved, "different")
    files = [["scripts/tests/test_review_run.py", None]]
    rig.set_files(files)
    ci9_receipt(rig, "claude-empirical", SONNET, approved, 3, files=files)
    ci9_receipt(
        rig,
        "codex",
        CODEX,
        approved,
        3,
        files=files,
        directory_lane="sol",
    )
    bug = ci9_receipt(
        rig,
        "codex",
        CODEX,
        side,
        2,
        files=files,
        directory_lane="sol",
        marker=False,
        bugs=1,
        verdict="changes_requested",
        name="pr-7-sol-r2/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: a open_bug_without_waiver: {bug}",
    )


def test_ci9_legacy_lane_less_lower_bug_never_uses_temporal_exemption(rig):
    repo, approved, head = unrelated_history(rig)
    side = push_side_head(repo, approved, "different")
    stale_pair(rig, approved)
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        side,
        1,
        bugs=1,
        verdict="changes_requested",
        name="legacy-lane-less/review-run.json",
    )
    document = json.loads(path.read_text())
    document.pop("lane")
    # Rewrite through the rig so the immutable index follows the new bytes.
    index = rig.store / "review-run.index"
    lines = index.read_text().splitlines()
    lines.pop()
    index.write_text("\n".join(lines) + "\n")
    path.unlink()
    rig.write("legacy-lane-less/review-run.json", document)
    result = ci9_result(rig, repo, head)
    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: a open_bug_without_waiver: {path}",
    )


def test_ci9_lane_less_runner_receipt_never_uses_temporal_exemption(rig):
    repo, approved, head = unrelated_history(rig)
    side = push_side_head(repo, approved, "different")
    stale_pair(rig, approved)
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        side,
        1,
        bugs=1,
        verdict="changes_requested",
        name="pr-7-claude-empirical-r1/review-run.json",
    )
    document = json.loads(path.read_text())
    document.pop("lane")
    index = rig.store / "review-run.index"
    lines = index.read_text().splitlines()
    lines.pop()
    index.write_text("\n".join(lines) + "\n")
    path.unlink()
    rig.write("pr-7-claude-empirical-r1/review-run.json", document)

    result = ci9_result(rig, repo, head)

    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: a open_bug_without_waiver: {path}",
    )


def test_ci9_selects_nearest_exact_first_parent_candidate(rig):
    repo, older, nearer = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, older)
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        nearer,
        3,
        name="nearer-claude/review-run.json",
    )
    ci9_receipt(rig, "sol", SOL, nearer, 3, name="nearer-sol/review-run.json")
    result = ci9_result(rig, repo, head)
    assert_ci9_acceptance(result, rig, head)
    assert result.stdout.startswith(accepted_line(nearer, head))


def test_ci9_selects_nearest_exact_set_over_an_older_clean_pair(rig):
    """A nearer exact set that is no carry head still wins over an older clean pair."""
    repo, older, nearer = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, older)
    harden = finding("scripts/tests/test_review_run.py", 2, "harden")
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        nearer,
        3,
        verdict="changes_requested",
        name="nearer-harden-claude/review-run.json",
        severity_rubric="v2",
        findings=[harden],
        cells={"block": 0, "harden": 1, "nit": 0},
        hardened_carried=[],
    )
    ci9_receipt(rig, "codex", CODEX, nearer, 1, name="nearer-codex/review-run.json")
    result = ci9_result(rig, repo, head, body=hl("scripts/tests/test_review_run.py", 2))
    assert_ci9_acceptance(result, rig, head)
    assert result.stdout.startswith(accepted_line(nearer, head))


def test_ci9_recheck_refuses_when_a_nearer_approved_head_appears(rig):
    repo, older, nearer = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, older)
    # A first-round receipt is no carry head, so the first check takes the
    # exact pair at `older`; the late receipt then completes a nearer exact pair.
    ci9_receipt(
        rig,
        "codex",
        CODEX,
        nearer,
        1,
        name="nearer-race-codex/review-run.json",
    )
    first = ci9_result(rig, repo, head)
    assert first.stdout.startswith(accepted_line(older, head)), first.stdout
    late = tiered(
        "claude-empirical",
        SONNET,
        "code",
        files=[["scripts/tests/test_review_run.py", None]],
        reviewed_head=nearer,
        round=3,
        round_order="enforced",
    )
    rig.write("nearer-race-claude/review-run.json", late)

    result = unrelated_verb(rig, sha=head, cwd=repo, approved_head=older,
                            extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})

    verb_refused(result, f"unrelated_update_refused: a approved_head_moved: expected={older} selected={nearer}\n")


def test_nearer_valid_carry_head_wins_over_a_valid_exact_pair(rig):
    repo, older, nearer = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, older)
    ci9_receipt(rig, "sol", SOL, nearer, 3, name="pr-7-sol-r3/review-run.json")

    result = ci9_result(rig, repo, head)

    assert_ci9_acceptance(result, rig, head)
    assert result.stdout.startswith(accepted_line(nearer, head))


def test_carry_forward_skips_scope_reads_without_opposite_family_candidate(reader, monkeypatch):
    first_parent = [f"{value:040x}" for value in range(5000)]
    current, previous = first_parent[:2]
    receipts = [
        {
            "path": "sol-r2",
            "family": "gpt",
            "lane": "sol",
            "lane_present": True,
            "doc": {"reviewed_head": current, "round": 2, "round_order": "enforced"},
        },
        {
            "path": "sol-r1",
            "family": "gpt",
            "lane": "sol",
            "lane_present": True,
            "doc": {"reviewed_head": previous, "round": 1, "round_order": "enforced"},
        },
    ]
    calls = []
    monkeypatch.setattr(reader, "_clean_approval", lambda *args: True)
    monkeypatch.setattr(
        reader, "_scope_at", lambda *args: (calls.append(args) or ([], digest([])))
    )

    carried = list(reader.carry_forward_candidates(
        receipts, first_parent, [], digest([]), git_dir="unused", base_ref="unused"
    ))

    assert carried == []
    assert calls == []


def test_ci9_invalid_nearest_candidate_does_not_fall_back(rig):
    repo, older, nearer = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    stale_pair(rig, older)
    bad = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        nearer,
        3,
        changed_files_sha256="0" * 64,
        name="nearer-bad/review-run.json",
    )
    ci9_receipt(rig, "sol", SOL, nearer, 3, name="nearer-sol/review-run.json")
    result = ci9_result(rig, repo, head)
    assert_ci9_refusal(
        result,
        rig,
        "unrelated_update_refused: a receipt_changed_files_mismatch: "
        f"{bad} changed_files_sha256={'0' * 64!r}, the pull request's files hash to "
        f"{digest(['scripts/tests/test_review_run.py'])}",
    )


def test_ci9_equal_tree_split_family_receipts_do_not_form_A(rig):
    repo, approved, head = unrelated_history(rig)
    equal = push_side_head(repo, approved, "empty")
    files = [["scripts/tests/test_review_run.py", None]]
    rig.set_files(files)
    ci9_receipt(rig, "claude-empirical", SONNET, approved, 2, files=files)
    ci9_receipt(rig, "sol", SOL, equal, 2, files=files)
    result = ci9_result(rig, repo, head)
    assert_ci9_refusal(
        result,
        rig,
        APPROVED_HEAD_MISSING,
    )


def test_ci9_pair_only_on_second_parent_does_not_form_A(rig):
    repo, approved, head = unrelated_history(rig)
    second_parent = repo_git(repo, "rev-parse", f"{head}^2")
    files = [["scripts/tests/test_review_run.py", None]]
    rig.set_files(files)
    ci9_receipt(rig, "claude-empirical", SONNET, second_parent, 2, files=files)
    ci9_receipt(rig, "sol", SOL, second_parent, 2, files=files)
    result = ci9_result(rig, repo, head)
    assert_ci9_refusal(
        result,
        rig,
        APPROVED_HEAD_MISSING,
    )


def test_ci9_duplicate_clean_off_chain_round_refuses(rig):
    repo, approved, head = unrelated_history(rig)
    side = push_side_head(repo, approved, "different")
    stale_pair(rig, approved)
    path = ci9_receipt(
        rig,
        "sol",
        SOL,
        side,
        2,
        name="duplicate-sol-r2/review-run.json",
    )
    baseline = (rig.store / "pr-7-sol-r2/review-run.json").resolve()
    result = ci9_result(rig, repo, head)
    paths = ",".join(sorted((str(baseline), str(path))))
    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: a receipt_round_duplicate: lane=sol round=2 paths={paths}",
    )


def test_ci9_baseline_round_is_required(rig):
    repo, approved, head = unrelated_history(rig)
    files = [["scripts/tests/test_review_run.py", None]]
    rig.set_files(files)
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        approved,
        2,
        files=files,
        round_value=DROP,
    )
    ci9_receipt(rig, "sol", SOL, approved, 2, files=files)
    result = ci9_result(rig, repo, head)
    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: a receipt_round_unknown: {path}",
    )


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        pytest.param({"verdict": None}, "receipt_incomplete", id="incomplete"),
        pytest.param({"open_bugs": None}, "receipt_open_bugs_unknown", id="unknown-bug-count"),
        pytest.param(
            {"verdict": "changes_requested", "open_bugs": 0},
            "receipt_contradictory",
            id="contradictory",
        ),
        pytest.param({"tier": "docs"}, "receipt_tier_below_diff", id="under-tier"),
        pytest.param(
            {"changed_files_sha256": "0" * 64},
            "receipt_changed_files_mismatch",
            id="bad-digest",
        ),
    ],
)
def test_ci9_equal_tree_receipt_gets_every_counted_check(rig, changes, reason):
    repo, approved, head = unrelated_history(rig)
    equal = push_side_head(repo, approved, "empty")
    stale_pair(rig, approved)
    path = ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        equal,
        3,
        name=f"equal-invalid-{reason}/review-run.json",
        **changes,
    )
    result = ci9_result(rig, repo, head)
    assert result.returncode == 2
    assert result.stdout.splitlines()[0].startswith(
        f"unrelated_update_refused: a {reason}: {path}"
    )
    assert result.gate.stdout.startswith("receipt_stale_head:")


def test_ci9_different_tree_clean_receipt_ignores_irrelevant_digest(rig):
    repo, approved, head = unrelated_history(rig)
    different = push_side_head(repo, approved, "different")
    stale_pair(rig, approved)
    ci9_receipt(
        rig,
        "claude-empirical",
        SONNET,
        different,
        3,
        changed_files_sha256="0" * 64,
        name="different-bad-digest/review-run.json",
    )
    result = ci9_result(rig, repo, head)
    assert_ci9_acceptance(result, rig, head)


def test_one_claude_family_record_only_docs_receipt_is_marked_single_family(rig):
    files = [["roadmaps/status.md", None]]
    rig.set_files(files)
    rig.write("one/review-run.json", tiered("claude-empirical", SONNET, "docs", files=files))

    result = merge_verb(rig)

    verb_ok(result)
    assert result.stdout.endswith(" single_family_docs\n"), result.stdout


def test_one_gpt_family_record_only_docs_receipt_still_needs_two_families(rig):
    files = [["roadmaps/status.md", None]]
    rig.set_files(files)
    rig.write("one/review-run.json", tiered("sol", SOL, "docs", files=files))

    verb_refused(merge_verb(rig), "receipt_one_family_only")


@pytest.mark.parametrize(
    "path",
    [
        "skills/session-handoff/references/25-step-06-write-back.md",
        "skills/orchestrate/references/confinement-broker.md",
        "skills/orchestrate/references/launch-seat-trust.md",
        "skills/_lib/standards/security.md",
        "AGENTS.md",
        "CLAUDE.md",
        "README.md",
    ],
)
def test_loaded_instruction_surfaces_refuse_one_family(path, rig, reader):
    files = [[path, None]]
    tier, _ = reader.diff_tier([path])
    model = OPUS if tier == "guard" else SONNET
    rig.set_files(files)
    rig.write(
        "claude/review-run.json",
        tiered("claude-empirical", model, tier, files=files),
    )

    verb_refused(merge_verb(rig), "receipt_one_family_only")


@pytest.mark.parametrize(
    "path",
    ["README.md", "docs/status.md", "tickets/closed.md", "CHANGELOG.md"],
)
def test_unmatched_docs_refuse_only_because_they_are_not_allowlisted(path, rig):
    files = [[path, None]]
    rig.set_files(files)
    rig.write(
        "claude/review-run.json",
        tiered("claude-empirical", SONNET, "docs", files=files),
    )

    verb_refused(merge_verb(rig), "receipt_one_family_only")


def test_record_only_allowlist_is_fixed_and_empty_input_refuses(reader):
    assert reader.RECORD_ONLY_DOC_PATTERNS == ("roadmaps/**",)
    assert reader.FOUNDRY_RECORD_ONLY_DOC_PATTERNS == ("topics/**", "inventory/**")
    assert reader.FOUNDRY_REPOSITORY == "smithadifd/foundry"
    assert reader.single_family_docs(["roadmaps/status.md"], "example/repo") is True
    with pytest.raises(reader.Refusal, match="changed_files_empty"):
        reader.single_family_docs([], FOUNDRY)


FOUNDRY = "smithadifd/foundry"
FOUNDRY_URL = f"https://github.com/{FOUNDRY}/pull/7"


def url_repo(url: str) -> str:
    """The pr_repo the review runner records for the pull request `url`."""
    return "/".join(url.split("/")[3:5]).casefold()


def one_claude_docs_receipt(rig, paths, url=URL):
    files = [[path, None] for path in paths]
    rig.set_files(files)
    rig.write(
        "claude/review-run.json",
        tiered("claude-empirical", SONNET, "docs", files=files, pr_repo=url_repo(url)),
    )
    return merge_verb(rig, url=url)


def assert_single_family_docs_merge(result, rig, url=URL):
    verb_ok(result)
    assert result.stdout.endswith(" single_family_docs\n"), result.stdout


# Owner decision 2026-11-03: topics/ and inventory/ count as record-only, in
# the foundry repository only.
def test_topics_doc_merges_on_one_claude_docs_receipt_in_foundry(rig, reader):
    assert_single_family_docs_merge(one_claude_docs_receipt(rig, ["topics/x.md"], FOUNDRY_URL), rig, FOUNDRY_URL)
    assert reader.single_family_docs(["topics/x.md"], FOUNDRY) is True


def test_inventory_doc_merges_on_one_claude_docs_receipt_in_foundry(rig, reader):
    assert_single_family_docs_merge(one_claude_docs_receipt(rig, ["inventory/x.md"], FOUNDRY_URL), rig, FOUNDRY_URL)
    assert reader.single_family_docs(["inventory/x.md"], FOUNDRY) is True


# roadmaps/ is record-only in any repository, as before.
def test_roadmaps_doc_still_merges_on_one_claude_docs_receipt_in_any_repository(rig, reader):
    assert_single_family_docs_merge(one_claude_docs_receipt(rig, ["roadmaps/x.md"]), rig)
    assert reader.single_family_docs(["roadmaps/x.md"], "example/repo") is True
    assert reader.single_family_docs(["roadmaps/x.md"], FOUNDRY) is True
    assert reader.single_family_docs(["roadmaps/x.md"], None) is True


def test_roadmaps_doc_merges_on_one_claude_docs_receipt_in_foundry(rig):
    assert_single_family_docs_merge(one_claude_docs_receipt(rig, ["roadmaps/x.md"], FOUNDRY_URL), rig, FOUNDRY_URL)


def test_record_folders_together_merge_on_one_claude_docs_receipt_in_foundry(rig, reader):
    paths = ["inventory/x.md", "roadmaps/x.md", "topics/x.md"]
    assert_single_family_docs_merge(one_claude_docs_receipt(rig, paths, FOUNDRY_URL), rig, FOUNDRY_URL)
    assert reader.single_family_docs(paths, FOUNDRY) is True


# Supervisor decision 2026-11-03: outside the foundry repository, topics/ and
# inventory/ keep two families, alone or beside roadmaps/.
@pytest.mark.parametrize(
    "paths",
    [["topics/x.md"], ["inventory/x.md"], ["roadmaps/x.md", "topics/x.md"]],
    ids=["topics", "inventory", "roadmaps-plus-topics"],
)
def test_foundry_only_folders_need_both_families_in_another_repository(paths, rig, reader):
    verb_refused(one_claude_docs_receipt(rig, paths), "receipt_one_family_only")
    assert reader.single_family_docs(paths, "example/repo") is False
    assert reader.single_family_docs(paths, None) is False
    assert reader.single_family_docs(paths, "") is False


# The repository must be exactly smithadifd/foundry, case-sensitively: GitHub
# resolves a pull request URL in any letter case, so a differently cased URL
# reaches the gate and keeps two families. roadmaps/ is unaffected.
@pytest.mark.parametrize(
    "slug",
    [
        "smithadifd/foundry-x",
        "smithadifd/foundr",
        "xsmithadifd/foundry",
        "other/foundry",
        "smithadifd/Foundry",
        "SMITHADIFD/foundry",
    ],
)
def test_near_miss_repository_needs_both_families_for_topics(slug, rig, reader):
    url = f"https://github.com/{slug}/pull/7"
    verb_refused(one_claude_docs_receipt(rig, ["topics/x.md"], url), "receipt_one_family_only")
    assert reader.single_family_docs(["topics/x.md"], slug) is False
    assert reader.single_family_docs(["roadmaps/x.md"], slug) is True


# Owner decision 2026-11-03: standards/, decisions/ and overviews/ stay two-family.
@pytest.mark.parametrize(
    "paths",
    [
        ["standards/x.md"],
        ["decisions/x.md"],
        ["overviews/x.md"],
        ["standards/x.md", "topics/x.md"],
        ["inventory/x.md", "decisions/x.md"],
    ],
    ids=["standards", "decisions", "overviews", "topics-plus-standards", "inventory-plus-decisions"],
)
def test_authority_folders_still_need_both_families(paths, rig, reader):
    verb_refused(one_claude_docs_receipt(rig, paths, FOUNDRY_URL), "receipt_one_family_only")
    assert reader.single_family_docs(paths, FOUNDRY) is False


# Patterns are anchored at the repository root, match whole segments and are
# case-sensitive: each near miss keeps two families, even in foundry.
@pytest.mark.parametrize(
    "path",
    [
        "a/topics/x.md",
        "topicsx/a.md",
        "Topics/x.md",
        "a/inventory/x.md",
        "inventoryx/a.md",
        "inventories/x.md",
        "topic/x.md",
    ],
)
def test_record_only_near_misses_still_need_both_families(path, rig, reader):
    verb_refused(one_claude_docs_receipt(rig, [path], FOUNDRY_URL), "receipt_one_family_only")
    assert reader.single_family_docs([path], FOUNDRY) is False


def test_record_only_folder_non_doc_still_needs_both_families(rig, reader):
    assert reader.single_family_docs(["topics/x.py"], FOUNDRY) is False
    files = [["topics/x.py", None]]
    rig.set_files(files)
    rig.write(
        "claude/review-run.json",
        tiered("claude-empirical", SONNET, "code", files=files, pr_repo=FOUNDRY),
    )
    verb_refused(merge_verb(rig, url=FOUNDRY_URL), "receipt_one_family_only")


def test_one_family_legacy_docs_receipt_refuses(rig):
    rig.set_files([["roadmaps/status.md", None]])
    rig.write("claude/review-run.json", receipt("claude-empirical", SONNET))

    verb_refused(merge_verb(rig), "receipt_one_family_only")


def test_one_family_non_docs_under_allowlisted_directory_refuses(rig):
    files = [["roadmaps/state.json", None]]
    rig.set_files(files)
    rig.write(
        "claude/review-run.json",
        tiered("claude-empirical", SONNET, "code", files=files),
    )

    verb_refused(merge_verb(rig), "receipt_one_family_only")


# A .txt-only change is code tier, even under the record-only allow-list, so
# one Claude-family receipt is not enough to merge it.
def test_one_family_txt_under_allowlisted_directory_is_code_and_refuses(rig, reader):
    path = "roadmaps/status.txt"
    files = [[path, None]]
    rig.set_files(files)
    rig.write(
        "claude/review-run.json",
        tiered("claude-empirical", SONNET, "code", files=files),
    )

    verb_refused(merge_verb(rig), "receipt_one_family_only")
    assert reader.diff_tier([path]) == ("code", [path])
    assert reader.single_family_docs([path], "example/repo") is False


def test_stale_second_family_still_refuses_one_family_for_instruction_docs(rig, reader):
    path = "skills/session-handoff/references/25-step-06-write-back.md"
    tier, _ = reader.diff_tier([path])
    rig.set_files([[path, None]])
    model = OPUS if tier == "guard" else SONNET
    rig.write("a/review-run.json", tiered("claude-empirical", model, tier, files=[[path, None]]))
    rig.write("b/review-run.json", receipt("sol", SOL, head=OTHER))

    result = merge_verb(rig)

    verb_refused(result, "receipt_one_family_only")


@pytest.mark.parametrize("suffix", ["/", "/."])
def test_equivalent_receipt_store_spellings_are_accepted(rig, suffix):
    files = [["roadmaps/status.md", None]]
    rig.set_files(files)
    rig.write("claude/review-run.json", tiered("claude-empirical", SONNET, "docs", files=files))

    verb_ok(store_verb(rig, receipts=str(rig.store) + suffix))
    result = merge_verb(rig, receipts=str(rig.store) + suffix)

    verb_ok(result)
    assert result.stdout.endswith(" single_family_docs\n"), result.stdout


def one_family_docs(rig, head=SHA):
    files = [["roadmaps/status.md", None]]
    rig.set_pr(head=head)
    rig.set_files(files)
    rig.write(
        f"claude-{head[:4]}/review-run.json",
        tiered("claude-empirical", SONNET, "docs", files=files, reviewed_head=head),
    )


def test_log_line_grammar_feeds_the_close_parser():
    written = f"merge-pr: single_family_docs {URL} head={SHA}\n"

    assert batch_receipt.parse_merge_digests(written) == frozenset(
        {batch_receipt.MergeEntry("example/repo", 7, SHA)}
    )


def test_stdout_digest_is_not_a_log_line():
    with pytest.raises(batch_receipt.Refusal, match="^single_family_docs_digest_malformed: line 1$"):
        batch_receipt.parse_merge_digests(f"merge-pr: merged {URL} head={SHA} squash single_family_docs\n")


def test_two_family_docs_pair_is_not_marked_single_family(rig):
    files = [["roadmaps/status.md", None]]
    rig.set_files(files)
    rig.write("claude/review-run.json", tiered("claude-empirical", SONNET, "docs", files=files))
    rig.write("sol/review-run.json", tiered("sol", SOL, "docs", files=files))

    result = merge_verb(rig)

    verb_ok(result)
    assert_unsuffixed(result)


def test_open_bug_without_waiver_refuses(rig):
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    rig.write(
        "sol/review-run.json",
        receipt("sol", "gpt-5.6-sol", bugs=1, verdict="changes_requested"),
    )
    result = merge_verb(rig)
    verb_refused(result, "open_bug_without_waiver")


def test_unknown_open_bug_count_refuses_even_with_waiver(rig):
    rig.set_pr(body=WAIVER_BODY)
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    rig.write(
        "sol/review-run.json",
        receipt("sol", "gpt-5.6-sol", bugs=None, verdict="changes_requested"),
    )
    verb_refused(merge_verb(rig), "receipt_open_bugs_unknown")


def test_waiver_line_lets_an_open_bug_through(rig):
    rig.set_pr(body=WAIVER_BODY)
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    rig.write(
        "sol/review-run.json",
        receipt("sol", "gpt-5.6-sol", bugs=1, verdict="changes_requested"),
    )
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


def test_waiver_does_not_lift_a_missing_family(rig):
    rig.set_pr(body=WAIVER_BODY)
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6", bugs=1))
    verb_refused(merge_verb(rig), "receipt_one_family_only")


def test_head_mismatch_refuses_before_any_merge_call(rig):
    rig.both()
    rig.set_pr(head=OTHER)
    result = merge_verb(rig)
    verb_refused(result, "head_mismatch")


def test_draft_and_closed_refuse(rig):
    rig.both()
    rig.set_pr(draft=True)
    verb_refused(merge_verb(rig), "pr_is_draft")
    rig.set_pr(state="CLOSED")
    verb_refused(merge_verb(rig), "pr_not_open")


def test_receipt_for_another_pull_request_refuses(rig):
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6", pr=8))
    rig.write("sol/review-run.json", receipt("sol", "gpt-5.6-sol"))
    verb_refused(merge_verb(rig), "receipt_wrong_pr")


URL_12 = "https://github.com/example/repo/pull/12"


def pr_pair(rig, number, head=SHA, pr=None, bugs=0, verdict="approved"):
    """Both families' receipts for one pull request, filed as the runner files them."""
    pr = number if pr is None else pr
    rig.write(
        f"pr-{number}-claude-empirical-r1/review-run.json",
        receipt("claude-empirical", "claude-sonnet-5-6", head=head, pr=pr, bugs=bugs, verdict=verdict),
    )
    rig.write(
        f"pr-{number}-sol-r1/review-run.json",
        receipt("sol", "gpt-5.6-sol", head=head, pr=pr, bugs=bugs, verdict=verdict),
    )


def test_shared_store_merges_each_pull_request_at_its_own_head(rig):
    """One store, two pull requests: each merges on its own receipts."""
    pr_pair(rig, 7)
    pr_pair(rig, 12, head=OTHER)
    result = merge_verb(rig)
    verb_ok(result)
    rig.set_pr(head=OTHER)
    result = merge_verb(rig, sha=OTHER, url=URL_12)
    verb_ok(result)


@pytest.mark.parametrize("other", [12, "12"])
def test_other_pull_request_receipts_on_the_same_head_never_count(rig, other):
    """Another PR's open-BUG receipts on the pinned head are skipped, not counted or blocking."""
    pr_pair(rig, 7)
    pr_pair(rig, 12, pr=other, bugs=2, verdict="changes_requested")
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "name,pr",
    [
        ("pr-7-sol-r1", 12),
        ("pr-7-sol-r1", "12"),
        ("pr-12-sol-r1", 13),
        ("pr-12-sol-r1", "13"),
        ("diff-sol-r1", 12),
        ("sol", 12),
        ("pr-012-sol-r1", 12),
        ("pr-12sol-r1", 12),
        ("pr-12-sol-r1/nested", 12),
        ("pr-1-sol-r1", True),
        ("pr-7-sol-r1", "7"),
    ],
)
def test_receipt_filed_where_its_pr_does_not_say_refuses(rig, name, pr):
    """A receipt naming another PR counts as that PR's only in that PR's own directory."""
    rig.both()
    rig.write(f"{name}/review-run.json", receipt("sol", "gpt-5.6-sol", pr=pr))
    verb_refused(merge_verb(rig), "receipt_wrong_pr")


def test_other_pr_receipt_at_the_store_root_refuses(rig):
    rig.both()
    rig.write("review-run.json", receipt("sol", "gpt-5.6-sol", pr=12))
    verb_refused(merge_verb(rig), "receipt_wrong_pr")


@pytest.mark.parametrize("pr", [None, "missing", "abc", "", "012", "12a", " 12", 12.0, True, -12, 0, [12], "7"])
def test_pr_field_that_is_not_another_pr_number_refuses(rig, pr):
    """Missing, non-numeric or oddly typed pr refuses; a string naming the gated PR is no match."""
    rig.both()
    doc = receipt("sol", "gpt-5.6-sol", pr=pr)
    if pr == "missing":
        del doc["pr"]
    rig.write("pr-12-sol-r1/review-run.json", doc)
    verb_refused(merge_verb(rig), "receipt_wrong_pr")


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"lane": "mystery"}, "receipt_lane_unknown"),
        ({"served_model": "claude-opus-5-6"}, "receipt_lane_family_mismatch"),
        ({"reviewed_head": "zz"}, "receipt_unparseable"),
        ({"reviewed_head": None}, "receipt_unparseable"),
        ({"lane": None, "served_model": "grok-4.6"}, "receipt_family_unrecognised"),
    ],
)
@pytest.mark.parametrize("other", [12, "12"])
def test_malformed_other_pr_receipt_still_refuses(rig, change, reason, other):
    rig.both()
    doc = receipt("sol", "gpt-5.6-sol", pr=other)
    doc.update(change)
    rig.write("pr-12-sol-r1/review-run.json", doc)
    verb_refused(merge_verb(rig), reason)


def test_unparseable_other_pr_receipt_still_refuses(rig):
    rig.both()
    rig.write("pr-12-sol-r1/review-run.json", '{"pr": 12, ', raw=True)
    verb_refused(merge_verb(rig), "receipt_unparseable")


def test_unindexed_other_pr_receipt_still_refuses(rig):
    rig.both()
    rig.write("pr-12-sol-r1/review-run.json", receipt("sol", "gpt-5.6-sol", pr=12), index=False)
    verb_refused(merge_verb(rig), "receipt_not_indexed")


@pytest.mark.parametrize("other", [12, "12"])
def test_only_other_pr_receipts_refuse_naming_the_skipped_count(rig, other):
    pr_pair(rig, 12, pr=other)
    result = merge_verb(rig)
    verb_refused(result, "receipt_missing")
    assert "(skipped 2 other-PR receipt(s))" in result.stdout, result.stdout


def test_one_family_beside_other_pr_receipts_names_the_skipped_count(rig):
    rig.set_files([[".claude/rules/harness.md", None]])
    rig.write("pr-7-claude-empirical-r1/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    pr_pair(rig, 12, pr="12")
    result = merge_verb(rig)
    verb_refused(result, "receipt_one_family_only")
    assert "(skipped 2 other-PR receipt(s))" in result.stdout, result.stdout


def test_stale_beside_other_pr_receipts_names_the_skipped_count(rig):
    pr_pair(rig, 7, head=OTHER)
    pr_pair(rig, 12)
    result = merge_verb(rig)
    verb_refused(result, "receipt_stale_head")
    assert "(skipped 2 other-PR receipt(s))" in result.stdout, result.stdout


def test_short_sha_refuses(rig):
    rig.both()
    result = rig.run(sha="aaaa")
    refused(result, rig, "sha_invalid")
    assert rig.calls() == []


def test_lane_result_envelope_never_counts_even_indexed(rig):
    """The runner writes only review-run.json; a lane-result envelope is not its receipt."""
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    rig.write(
        "sol.result.json",
        {
            "schema": "lane-result/v1",
            "served_model": "gpt-5.6-sol",
            "completion_state": "completed",
            "reviewed_head": SHA,
            "open_bugs": 0,
        },
    )
    verb_refused(merge_verb(rig), "receipt_unrecognised")


def one_open_bug(rig, body):
    rig.set_pr(body=body)
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    rig.write(
        "sol/review-run.json",
        receipt("sol", "gpt-5.6-sol", bugs=1, verdict="changes_requested"),
    )
    return merge_verb(rig)


REASON = "the path is unreachable because nobody calls it"


@pytest.mark.parametrize(
    "line",
    [
        "Waiver: not applicable",
        "Waiver: abcdefgh",
        f"Waiver: /abs/path:1 — {REASON}",
        f"Waiver: ../x:1 — {REASON}",
        f"Waiver: a/../x:1 — {REASON}",
        f"Waiver: x.sh:0 — {REASON}",
        f"Waiver: x.sh:abc — {REASON}",
        "Waiver: x.sh:3 — too short",
    ],
)
def test_malformed_waiver_refuses_and_names_the_grammar(rig, line):
    result = one_open_bug(rig, "Summary\n" + line + "\n")
    verb_refused(result, "open_bug_without_waiver")
    assert "Waiver: <repo-relative-path>:<line>" in result.stdout


@pytest.mark.parametrize("path", ["scripts/foo.py", "a.sh", "docs/a-b/c_d.md"])
def test_well_formed_waiver_passes(rig, path):
    result = one_open_bug(rig, f"Summary\nWaiver: {path}:42 — {REASON}\n")
    assert result.returncode == 0, result.stdout


def test_symlinked_receipt_refuses_by_name(rig):
    rig.both()
    rig.write("real/review-run.json", receipt("sol", "gpt-5.6-sol", bugs=3, verdict="changes_requested"))
    (rig.store / "s").mkdir()
    (rig.store / "s" / "review-run.json").symlink_to(rig.store / "real" / "review-run.json")
    verb_refused(merge_verb(rig), "receipt_symlink")


def test_receipt_under_symlinked_directory_refuses_by_name(rig):
    rig.both()
    outside = rig.dir / "outside"
    outside.mkdir()
    (outside / "review-run.json").write_text(
        json.dumps(receipt("sol", "gpt-5.6-sol", bugs=3, verdict="changes_requested"))
    )
    (rig.store / "linked").symlink_to(outside, target_is_directory=True)
    verb_refused(merge_verb(rig), "receipt_symlink")


def test_unparseable_non_receipt_json_refuses_by_name(rig):
    rig.both()
    rig.write("partial/review-run.json", '{"schema": ', raw=True)
    verb_refused(merge_verb(rig), "receipt_unparseable")


def test_wrong_shape_json_refuses_by_name(rig):
    rig.both()
    rig.write("list/review-run.json", [1, 2])
    verb_refused(merge_verb(rig), "receipt_unparseable")


def test_unrecognised_json_dict_refuses_by_name(rig):
    rig.both()
    rig.write("x-review.json", receipt("sol", "gpt-5.6-sol", bugs=3, verdict="changes_requested"))
    verb_refused(merge_verb(rig), "receipt_unrecognised")


def test_unlistable_subdirectory_refuses_by_name(rig):
    rig.both()
    sub = rig.store / "locked"
    sub.mkdir()
    (sub / "review-run.json").write_text(
        json.dumps(receipt("sol", "gpt-5.6-sol", bugs=3, verdict="changes_requested"))
    )
    sub.chmod(0)
    try:
        verb_refused(merge_verb(rig), "receipt_unreadable")
    finally:
        sub.chmod(0o755)


@pytest.mark.parametrize(
    "model",
    ["not-claude", "claude", "unverified", "", "claude-", "Claude-opus-5-5", "opus-5-5", "grok-4.6"],
)
def test_unrecognised_family_refuses_by_name(rig, model):
    rig.write("a/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    rig.write("b/review-run.json", receipt("sol", model))
    verb_refused(merge_verb(rig), "receipt_family_unrecognised")


def test_not_claude_plus_gpt_does_not_pass_as_two_families(rig):
    rig.write("a/review-run.json", receipt("claude-empirical", "not-claude"))
    rig.write("b/review-run.json", receipt("sol", "gpt-5.6-sol"))
    verb_refused(merge_verb(rig), "receipt_family_unrecognised")


@pytest.mark.parametrize(
    "claude_model,gpt_model",
    [
        ("anthropic/claude-opus-5-6", "openai-codex/gpt-5.6-sol"),
        ("claude-opus-5-6", "openai/gpt-5.5"),
        ("claude-sonnet-5-6", "gpt-5.6-sol"),
    ],
)
def test_recognised_family_ids_merge(rig, claude_model, gpt_model):
    rig.write("a/review-run.json", receipt("claude-empirical", claude_model))
    rig.write("b/review-run.json", receipt("codex", gpt_model))
    assert merge_verb(rig).returncode == 0


def test_sol_refusal_codex_fallback_receipt_counts_as_the_gpt_family(rig):
    """A --lane sol round run on Codex after a cyber_policy refusal: lane codex, in the
    Sol directory, with its record-only fallback field, plus Claude: two families."""
    rig.write("pr-7-claude-empirical-r1/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    fallback = {
        **receipt("codex", "gpt-6-sol"),
        "fallback": {"from": "sol", "reason": "cyber_policy", "sol_raw_output_path": "/dev/null"},
    }
    rig.write("pr-7-sol-r1/review-run.json", fallback)
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "lane,model",
    [("claude-empirical", "gpt-5.6-sol"), ("sol", "claude-opus-5-6"), ("codex", "claude-opus-5-6")],
)
def test_lane_must_match_its_family(rig, lane, model):
    other = ("sol", "gpt-5.6-sol") if lane == "claude-empirical" else ("claude-empirical", "claude-opus-5-6")
    rig.write("a/review-run.json", receipt(lane, model))
    rig.write("b/review-run.json", receipt(*other))
    verb_refused(merge_verb(rig), "receipt_lane_family_mismatch")


def test_unknown_lane_refuses_by_name(rig):
    rig.write("a/review-run.json", receipt("mystery", "claude-opus-5-6"))
    rig.write("b/review-run.json", receipt("sol", "gpt-5.6-sol"))
    verb_refused(merge_verb(rig), "receipt_lane_unknown")


def test_changes_requested_with_zero_bugs_is_contradictory(rig):
    rig.set_pr(body=WAIVER_BODY)
    rig.write("a/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6", verdict="changes_requested"))
    rig.write("b/review-run.json", receipt("sol", "gpt-5.6-sol", verdict="changes_requested"))
    verb_refused(merge_verb(rig), "receipt_contradictory")


def test_planted_receipt_pair_in_a_handback_dir_refuses(rig):
    """Receipts a builder writes into a hand-back directory never count, index and all."""
    rig.store = new_store(rig.dir / "wave" / "handback" / "row-r2")
    rig.both()
    verb_refused(merge_verb(rig), "receipt_store_in_handback")


def test_receipt_edited_by_one_byte_after_indexing_refuses(rig):
    rig.both()
    path = rig.store / "sol" / "review-run.json"
    data = path.read_bytes()
    edited = data.replace(b'"round": 1', b'"round": 2', 1)
    assert len(edited) == len(data) and sum(a != b for a, b in zip(data, edited)) == 1
    path.write_bytes(edited)
    verb_refused(merge_verb(rig), "receipt_not_indexed")


def test_receipt_the_index_does_not_name_refuses(rig):
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    rig.write("sol/review-run.json", receipt("sol", "gpt-5.6-sol"), index=False)
    verb_refused(merge_verb(rig), "receipt_not_indexed")


def test_missing_index_refuses(rig):
    rig.both()
    (rig.store / "review-run.index").unlink()
    verb_refused(merge_verb(rig), "receipt_index_missing")


def test_symlinked_index_refuses(rig):
    rig.both()
    index = rig.store / "review-run.index"
    moved = rig.dir / "index-elsewhere"
    index.rename(moved)
    index.symlink_to(moved)
    verb_refused(merge_verb(rig), "receipt_index_symlink")


def test_unparseable_index_refuses(rig):
    rig.both()
    with (rig.store / "review-run.index").open("a", encoding="utf-8") as handle:
        handle.write("not an index line\n")
    verb_refused(merge_verb(rig), "receipt_index_unparseable")


def test_symlinked_store_refuses(rig):
    rig.both()
    link = rig.dir / "store-link"
    link.symlink_to(rig.store, target_is_directory=True)
    rig.store = link
    verb_refused(merge_verb(rig), "receipt_store_symlink")


def test_missing_store_refuses(rig):
    rig.store = rig.dir / "absent"
    verb_refused(merge_verb(rig), "receipt_store_missing")


def test_store_inside_a_git_worktree_refuses(rig):
    repo = rig.dir / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    rig.store = new_store(repo / "notes" / "receipts")
    rig.both()
    verb_refused(merge_verb(rig), "receipt_store_in_lane_root")


def test_store_under_omp_refuses(rig):
    rig.store = new_store(rig.dir / ".omp" / "receipts")
    rig.both()
    verb_refused(merge_verb(rig), "receipt_store_in_lane_root")


def test_store_under_a_registered_lane_root_refuses(rig):
    rig.both()
    (rig.dir / "lane-roots.tsv").write_text(
        "path\trepo\tbranch\tcreated_at\n"
        f"{os.path.realpath(rig.store)}\t/repo\trow\t2026-10-19T00:00:00Z\n"
    )
    verb_refused(merge_verb(rig), "receipt_store_in_lane_root")


def lane_settings(rig, allow, deny=()):
    """A lane settings file as the review runner renders it beside the store."""
    (rig.dir / "pr-7-claude-empirical-r1.settings.json").write_text(json.dumps({
        "permissions": {"allow": [], "deny": ["Edit", "Write", "NotebookEdit"]},
        "sandbox": {
            "enabled": True,
            "filesystem": {"allowWrite": [str(path) for path in allow],
                           "denyWrite": [str(path) for path in deny]},
        },
    }))


@pytest.mark.parametrize("writable", ["scratch", "store", "store-subdir"])
def test_store_a_rendered_lane_settings_file_lets_a_lane_write_refuses(rig, writable):
    """A lane granted the store (or a parent of it) could plant the other family's receipt."""
    rig.both()
    root = {
        "scratch": rig.dir,
        "store": rig.store,
        "store-subdir": rig.store / "sol",
    }[writable]
    lane_settings(rig, [rig.dir / "handback" / "row" / "probes", root])
    result = merge_verb(rig)
    verb_refused(result, "receipt_store_lane_writable")
    if writable == "store-subdir":
        # A lane that may write inside the store can add a receipt to it.
        assert ", inside the store)" in result.stdout, result.stdout


def test_store_beside_settings_that_keep_lanes_out_still_merges(rig):
    rig.both()
    lane_settings(
        rig,
        [rig.dir / "handback" / "row" / "probes", rig.dir / "tmp"],
        deny=[rig.dir / "repo", rig.store],
    )
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("content", ["not json", "{}", '{"sandbox": {"filesystem": {"allowWrite": ["relative"]}}}'])
def test_unreadable_lane_settings_beside_the_store_refuses(rig, content):
    rig.both()
    (rig.dir / "pr-7-claude-empirical-r1.settings.json").write_text(content)
    verb_refused(merge_verb(rig), "receipt_store_lane_writable")


def test_store_writable_by_others_refuses(rig):
    rig.both()
    rig.store.chmod(0o777)
    try:
        verb_refused(merge_verb(rig), "receipt_store_permissions")
    finally:
        rig.store.chmod(0o755)


# ---------------------------------------------------------------------------
# The review tier a change needs, from its own files (scripts/review_receipts.py).
# The reader is loaded from beside SCRIPT, so MERGE_PR_UNDER_TEST redirects
# these unit tests to a scratch copy too.


@pytest.fixture(scope="module")
def reader():
    path = SCRIPT.parent / "review_receipts.py"
    spec = importlib.util.spec_from_file_location("review_receipts_under_test", path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def _guard_paths_copy(tmp_path, payload=None):
    scripts = tmp_path / "kit" / "scripts"
    scripts.mkdir(parents=True)
    path = scripts / "review_receipts.py"
    shutil.copy2(SCRIPT.parent / path.name, path)
    policy = scripts.parent / "guard-paths.json"
    if payload is None:
        shutil.copy2(SCRIPT.parent.parent / policy.name, policy)
        shutil.copytree(SCRIPT.parent.parent / "guard-paths.d", scripts.parent / "guard-paths.d")
    else:
        policy.write_bytes(payload)
        (scripts.parent / "guard-paths.d").mkdir()
    return path, policy


def _guard_paths_module(path):
    spec = importlib.util.spec_from_file_location("guard_paths_scratch_reader", path)
    module = importlib.util.module_from_spec(spec)
    return spec, module


def _guard_paths_import(path):
    spec, module = _guard_paths_module(path)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def test_guard_paths_load_from_script_root(tmp_path, monkeypatch):
    path, _ = _guard_paths_copy(
        tmp_path, json.dumps({"version": 1, "patterns": ["external/selected/**"]}).encode()
    )
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    (decoy / "guard-paths.json").write_text(
        json.dumps({"version": 1, "patterns": ["external/decoy/**"]})
    )
    # A folder read from the working directory would refuse this entry.
    (decoy / "guard-paths.d").mkdir()
    (decoy / "guard-paths.d" / "stray").write_text("")
    monkeypatch.chdir(decoy)
    module = _guard_paths_import(path)
    assert module.diff_tier(["external/selected/x.py"]) == ("guard", ["external/selected/x.py"])
    assert module.diff_tier(["external/decoy/x.py"]) == ("code", ["external/decoy/x.py"])


def test_guard_paths_join_preserves_order(tmp_path):
    patterns = ["external/second/**", "EXTERNAL/first/**"]
    path, _ = _guard_paths_copy(
        tmp_path, json.dumps({"version": 1, "patterns": patterns}).encode()
    )
    module = _guard_paths_import(path)
    assert type(module.GUARD_PATTERNS) is tuple
    assert module.GUARD_PATTERNS == GUARD_PATHS_FLOOR + tuple(patterns)
    assert module.diff_tier(["EXTERNAL/SECOND/x.py"]) == ("guard", ["EXTERNAL/SECOND/x.py"])


GUARD_PATHS_FLOOR = (
    "scripts/review",
    "scripts/review_receipts.py",
    "scripts/receipt-lane-folders.txt",
    "guard-paths.json",
    "guard-path-examples.json",
    "guard-paths.d/**",
    "guard-path-examples.d/**",
)


def test_guard_paths_code_floor_is_exact(reader):
    # Authority data stays in code, so configurable patterns can never be the
    # only thing that says an authority file is guard.
    assert reader._STATIC_GUARD_PATTERNS == GUARD_PATHS_FLOOR
    assert reader.GUARD_PATTERNS[:len(GUARD_PATHS_FLOOR)] == GUARD_PATHS_FLOOR


@pytest.mark.parametrize("path", GUARD_PATHS_FLOOR)
def test_guard_paths_policy_files_are_guard(reader, path):
    assert path in reader._STATIC_GUARD_PATTERNS
    assert reader.diff_tier([path]) == ("guard", [path])


@pytest.mark.parametrize("path", GUARD_PATHS_FLOOR)
def test_guard_paths_floor_holds_with_a_short_table(tmp_path, path):
    # A data file that lists none of the floor still leaves each floor file,
    # guard-paths.json alone included, at guard tier.
    reader_path, _ = _guard_paths_copy(
        tmp_path, json.dumps({"version": 1, "patterns": ["external/other/**"]}).encode()
    )
    module = _guard_paths_import(reader_path)
    assert module.diff_tier([path]) == ("guard", [path])


def test_adapters_telemetry_shipped_guard_pattern(reader):
    pattern = "scripts/adapters/telemetry/**"
    assert pattern in reader.GUARD_PATTERNS, "adapters telemetry guard pattern missing"
    assert pattern.replace("adapters", "lanes") not in reader.GUARD_PATTERNS, (
        "obsolete telemetry guard pattern still shipped"
    )


LANES_VENDOR_CONTROLS = (
    "scripts/check-lanes-vendor.py",
    "scripts/vendor-lanes.py",
    "scripts/check-core-vendor.py",
    "scripts/vendor-core.py",
)


@pytest.mark.parametrize("path", LANES_VENDOR_CONTROLS)
def test_lanes_vendor_controls_require_guard(reader, path):
    """The lanes checker and bump, and the shared drift check and bump that
    decide a lanes member's bytes and mode, are guard tier in any case
    spelling; a sibling name stays code."""
    assert reader.diff_tier([path]) == ("guard", [path])
    folded = path.upper()
    assert reader.diff_tier([folded]) == ("guard", [folded])
    sibling = path.replace(".py", "-old.py")
    assert reader.diff_tier([sibling]) == ("code", [sibling])


def test_design_triggers_guard_addition_preserves_inventory(reader):
    """The registration pattern and example are present once, beside design_block.py."""
    pattern = "skills/orchestrate/design-triggers.d/**"
    patterns = list(reader.GUARD_PATTERNS[len(reader._STATIC_GUARD_PATTERNS):])
    assert patterns.count(pattern) == 1, "design trigger data guard pattern missing or duplicated"
    assert patterns.index(pattern) == patterns.index("skills/orchestrate/design_block.py") + 1
    examples = list(GUARD_EXAMPLES)
    pair = (pattern, "skills/orchestrate/design-triggers.d/example-only.json")
    assert examples.count(pair) == 1, "design trigger data guard example missing or duplicated"
    assert examples.index(pair) == examples.index(
        ("skills/orchestrate/design_block.py", "skills/orchestrate/design_block.py")
    ) + 1
    assert reader.diff_tier([pair[1]]) == ("guard", [pair[1]])
    # diff_tier is the guard reader's classification: casefolded, ** is zero or
    # more segments, and a guard match beats the docs tier. The sibling folder
    # is a different segment, so it stays code.
    nested = "skills/orchestrate/design-triggers.d/nested/trigger.json"
    markdown = "skills/orchestrate/design-triggers.d/note.md"
    bare = "skills/orchestrate/design-triggers.d"
    folded = "SKILLS/ORCHESTRATE/DESIGN-TRIGGERS.D/EXAMPLE-ONLY.JSON"
    sibling = "skills/orchestrate/design-triggers.d-old/x.py"
    assert reader.guard_match(nested) == [pattern], nested
    assert reader.diff_tier([nested]) == ("guard", [nested]), nested
    assert reader.guard_match(markdown) == [pattern], markdown
    assert reader.diff_tier([markdown]) == ("guard", [markdown]), markdown
    assert reader.guard_match(bare) == [pattern], bare
    assert reader.diff_tier([bare]) == ("guard", [bare]), bare
    assert reader.guard_match(folded) == [pattern], folded
    assert reader.diff_tier([folded]) == ("guard", [folded]), folded
    assert reader.guard_match(sibling) == [], sibling
    assert reader.diff_tier([sibling]) == ("code", [sibling]), sibling


GUARD_PATHS_INVALID = [
    pytest.param("missing", None, "guard_paths_missing", id="missing"),
    pytest.param("unreadable", None, "guard_paths_unreadable", id="unreadable"),
    pytest.param("bytes", b"\xff", "guard_paths_not_utf8", id="not-utf8"),
    pytest.param("bytes", b"{", "guard_paths_not_json", id="not-json"),
    *[
        pytest.param("json", value, "guard_paths_type_invalid", id=name)
        for name, value in [
            ("object-list", []),
            ("object-null", None),
            ("missing-version", {"patterns": ["external/**"]}),
            ("missing-patterns", {"version": 1}),
            ("extra-key", {"version": 1, "patterns": ["external/**"], "extra": 1}),
            ("shape-before-version", {"version": False}),
            ("patterns-before-version", {"version": False, "patterns": None}),
            ("patterns-string", {"version": 1, "patterns": "external/**"}),
            ("patterns-object", {"version": 1, "patterns": {}}),
        ]
    ],
    *[
        pytest.param("json", {"version": value, "patterns": ["external/**"]},
                     "guard_paths_version_invalid", id=name)
        for name, value in [
            ("version-true", True), ("version-false", False), ("version-float", 1.0),
            ("version-string", "1"), ("version-null", None), ("version-two", 2),
        ]
    ],
    pytest.param("json", {"version": 1, "patterns": []}, "guard_paths_empty", id="empty"),
    *[
        pytest.param("json", {"version": 1, "patterns": [value]},
                     "guard_paths_pattern_empty", id=name)
        for name, value in [("pattern-empty", ""), ("pattern-whitespace", " \t\n")]
    ],
    *[
        pytest.param("json", {"version": 1, "patterns": [value]},
                     "guard_paths_pattern_type_invalid", id=name)
        for name, value in [("pattern-int", 1), ("pattern-bool", False), ("pattern-null", None)]
    ],
    pytest.param("json", {"version": 1, "patterns": ["external/**", "EXTERNAL/**"]},
                 "guard_paths_duplicate", id="duplicate"),
    pytest.param("json", {"version": 1, "patterns": ["SCRIPTS/REVIEW"]},
                 "guard_paths_duplicate", id="static-collision"),
    # A second `patterns` key would replace the whole table in json.loads.
    pytest.param("bytes", b'{"version": 1, "patterns": ["external/**"], "patterns": ["other/**"]}',
                 "guard_paths_type_invalid", id="duplicate-key"),
    # One case per grammar rule: a pattern that could never match a path.
    *[
        pytest.param("json", {"version": 1, "patterns": ["external/ok/**", value]},
                     "guard_paths_pattern_grammar", id=name)
        for name, value in [
            ("grammar-padded", " external/spaces/** "),
            ("grammar-inner-space", "external/two words/**"),
            ("grammar-non-ascii", "external/caf\u00e9/**"),
            ("grammar-backslash", "external\\windows/**"),
            ("grammar-leading-slash", "/external/**"),
            ("grammar-empty-segment", "external//x.py"),
            ("grammar-trailing-slash", "external/x/"),
            ("grammar-dot-segment", "./external/x.py"),
            ("grammar-dot-dot-segment", "external/../x.py"),
        ]
    ],
]


def _invalidate_guard_paths(policy, mode, value):
    if mode == "missing":
        policy.unlink()
    elif mode == "unreadable":
        policy.unlink()
        policy.mkdir()
    elif mode == "bytes":
        policy.write_bytes(value)
    else:
        policy.write_text(json.dumps(value), encoding="utf-8")


# The shared table of bad files, and one more: this key is not in the grammar.
FILE_INVALID = [
    *GUARD_PATHS_INVALID,
    pytest.param("json", {"version": 1, "patterns": ["external/**"], "merge_path": ["external/**"]},
                 "guard_paths_type_invalid", id="merge-path-key"),
]


# Loader cases use made-up parts: the scratch reader's part table is replaced,
# so no case here names a real part's file.
FRAGMENT_PARTS = {"alpha": ("alpha-a", "alpha-b"), "beta": ("beta",)}
FRAGMENT_FILES = {"alpha": ["alpha-a/x"], "beta": ["beta/x"]}
GUARD_PATHS_SLOTS = ("root", *FRAGMENT_PARTS)
_GUARD_PART_TABLE = re.compile(r"^_GUARD_PART_SIGNALS = \{\n.*?^\}\n", re.MULTILINE | re.DOTALL)


def _guard_table(*patterns):
    return json.dumps({"version": 1, "patterns": list(patterns)})


def _fragment_tree(tmp_path, root=("external/root/**",), fragments=None, signals=(), parts=FRAGMENT_PARTS):
    """A scratch reader whose part table is `parts`, with these root patterns,
    part files and signal directories."""
    kit = tmp_path / "kit"
    (kit / "scripts").mkdir(parents=True)
    source = (SCRIPT.parent / "review_receipts.py").read_text(encoding="utf-8")
    assert len(_GUARD_PART_TABLE.findall(source)) == 1
    table = "_GUARD_PART_SIGNALS = %r\n" % (parts,)
    path = kit / "scripts" / "review_receipts.py"
    path.write_text(_GUARD_PART_TABLE.sub(lambda _: table, source), encoding="utf-8")
    (kit / "guard-paths.json").write_text(_guard_table(*root))
    folder = kit / "guard-paths.d"
    folder.mkdir()
    (folder / ".keep").write_text("")
    for part, patterns in (fragments or {}).items():
        (folder / (part + ".json")).write_text(_guard_table(*patterns))
    for signal in signals:
        (kit / signal).mkdir(parents=True, exist_ok=True)
    return path


def _guard_cli(path):
    return subprocess.run([sys.executable, "-I", str(path), "identity"], capture_output=True, text=True)


def _guard_import_refusal(path, reason):
    """The import's refusal text; no table is left behind."""
    spec, module = _guard_paths_module(path)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        assert type(exc).__name__ == "Refusal", repr(exc)
        text = str(exc)
    else:
        pytest.fail(f"{reason}: loaded without a refusal: {module.GUARD_PATTERNS}")
    finally:
        sys.dont_write_bytecode = previous
    assert text.split(":")[0] == reason, text
    assert not hasattr(module, "GUARD_PATTERNS")
    return text


def _guard_refusal(path, reason):
    """The refusal, at import and from the command, which exits 2 and prints it."""
    text = _guard_import_refusal(path, reason)
    result = _guard_cli(path)
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout == text + "\n"
    assert result.stderr == ""
    return text


def _guard_slot(tmp_path, slot):
    """A tree whose every guard file is good, and the file `slot` names."""
    path = _fragment_tree(tmp_path, fragments=FRAGMENT_FILES, signals=("alpha-a", "beta"))
    kit = path.parent.parent
    return path, kit / "guard-paths.json" if slot == "root" else kit / "guard-paths.d" / f"{slot}.json"


def _slot_reason(slot, reason):
    """A part file that is gone, or is a directory, refuses under the folder's own names."""
    if slot == "root":
        return reason
    return {
        "guard_paths_missing": "guard_paths_fragment_missing",
        "guard_paths_unreadable": "guard_paths_entry_invalid",
    }.get(reason, reason)


def _slot_named(slot, mode, policy):
    return slot if mode == "missing" and slot != "root" else policy.name


@pytest.mark.parametrize("slot", GUARD_PATHS_SLOTS)
@pytest.mark.parametrize("mode, value, reason", FILE_INVALID)
def test_guard_paths_loader_refuses_without_downgrade(tmp_path, slot, mode, value, reason):
    path, policy = _guard_slot(tmp_path, slot)
    _invalidate_guard_paths(policy, mode, value)
    text = _guard_import_refusal(path, _slot_reason(slot, reason))
    assert _slot_named(slot, mode, policy) in text


@pytest.mark.parametrize("slot", GUARD_PATHS_SLOTS)
@pytest.mark.parametrize("mode, value, reason", FILE_INVALID)
def test_guard_paths_cli_refuses(tmp_path, slot, mode, value, reason):
    path, policy = _guard_slot(tmp_path, slot)
    _invalidate_guard_paths(policy, mode, value)
    result = _guard_cli(path)
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout.startswith(_slot_reason(slot, reason) + ":")
    assert _slot_named(slot, mode, policy) in result.stdout
    assert result.stderr == ""


@pytest.mark.parametrize("mode, value, reason", GUARD_PATHS_INVALID)
def test_guard_paths_merge_refuses_before_gh(rig, mode, value, reason):
    _invalidate_guard_paths(rig.script.parent.parent / "guard-paths.json", mode, value)
    result = merge_verb(rig)
    verb_refused(result, reason)


def test_guard_paths_scratch_reader_requires_policy(tmp_path, reader):
    scripts = receipt_rig.make(tmp_path)
    module = _guard_paths_import(scripts / "review_receipts.py")
    assert module.GUARD_PATTERNS == reader.GUARD_PATTERNS
    for path in EXTERNAL_GUARD_REAL_PATHS:
        assert module.diff_tier([path]) == ("guard", [path])
    folder = scripts.parent / "guard-paths.d"
    folder.rename(scripts.parent / "moved-away")
    with pytest.raises(Exception, match="guard_paths_dir_missing") as caught:
        _guard_paths_import(scripts / "review_receipts.py")
    assert type(caught.value).__name__ == "Refusal"
    (scripts.parent / "moved-away").rename(folder)
    (scripts.parent / "guard-paths.json").unlink()
    with pytest.raises(Exception, match="guard_paths_missing") as caught:
        _guard_paths_import(scripts / "review_receipts.py")
    assert type(caught.value).__name__ == "Refusal"


def test_guard_paths_rig_copies_the_folder_only_when_present(tmp_path):
    source = receipt_rig.make(tmp_path / "source")
    folder = source.parent / "guard-paths.d"
    original = receipt_rig.SOURCE.parent / "guard-paths.d"
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == {
        p.name: p.read_bytes() for p in original.iterdir()
    }

    folder.rename(folder.with_name("moved-away"))
    scripts = receipt_rig.make(tmp_path / "destination", source=source)
    _guard_import_refusal(scripts / "review_receipts.py", "guard_paths_dir_missing")


def test_guard_paths_scratch_copy_honors_selected_source(tmp_path):
    (tmp_path / "source").mkdir()
    (tmp_path / "destination").mkdir()
    source = receipt_rig.make(tmp_path / "source")
    (source.parent / "guard-paths.json").unlink()
    with pytest.raises(FileNotFoundError, match="guard-paths.json"):
        receipt_rig.make(tmp_path / "destination", source=source)


def test_the_merge_verb_refuses_without_the_guard_folder(rig):
    folder = rig.script.parent.parent / "guard-paths.d"
    folder.rename(folder.with_name("moved-away"))
    verb_refused(merge_verb(rig), "guard_paths_dir_missing")


# ---------------------------------------------------------------------------
# The part files under guard-paths.d: the folder, when a part's file is
# required, what it may name, and how it joins the table.


def test_shipped_guard_table_is_the_floor_the_root_file_and_every_part_file(reader):
    top = SCRIPT.parent.parent
    expected = list(GUARD_PATHS_FLOOR)
    expected += json.loads((top / "guard-paths.json").read_text())["patterns"]
    names = [name for name in sorted(os.listdir(top / "guard-paths.d")) if not name.startswith(".")]
    for name in names:
        expected += json.loads((top / "guard-paths.d" / name).read_text())["patterns"]
    assert reader.GUARD_PATTERNS == tuple(expected)


def test_shipped_folder_names_are_exactly_the_reader_s_parts(reader):
    # A tree without a part's directories loads without that part's file, so the
    # reader alone would not miss a file that is gone from here.
    names = sorted(os.listdir(SCRIPT.parent.parent / "guard-paths.d"))
    assert names == sorted([".keep", *(part + ".json" for part in reader._GUARD_PART_SIGNALS)])


def _joined(*segments):
    return "/".join(segments)


# Spelled from segments: the layer report counts a quoted path of another part.
SHIPPED_PART_SIGNALS = {
    "adapters": ("integrations", _joined("scripts", "adapters"), _joined("scripts", "unattended")),
    "jobs": ("jobs",),
    "seats": (_joined("skills", "launch-seat"), _joined("skills", "orchestrate", "references", "seat-cards")),
}


def test_shipped_part_table_is_exact(reader):
    assert reader._GUARD_PART_SIGNALS == SHIPPED_PART_SIGNALS


@pytest.mark.parametrize(
    "part, signal",
    [(part, signal) for part, signals in SHIPPED_PART_SIGNALS.items() for signal in signals],
)
def test_each_shipped_signal_requires_its_part_file(tmp_path, part, signal):
    path, _ = _guard_paths_copy(tmp_path, _guard_table("external/other/**").encode())
    (path.parent.parent / signal).mkdir(parents=True, exist_ok=True)
    text = _guard_refusal(path, "guard_paths_fragment_missing")
    assert text == f"guard_paths_fragment_missing: {part} ({signal} exists)"


def test_a_copy_of_the_shipped_reader_carries_the_shipped_part_files(tmp_path, reader):
    path, _ = _guard_paths_copy(tmp_path)
    assert _guard_paths_import(path).GUARD_PATTERNS == reader.GUARD_PATTERNS


def test_launchd_kit_alone_requires_no_part_file(tmp_path):
    path, _ = _guard_paths_copy(tmp_path, _guard_table("external/other/**").encode())
    (path.parent.parent / "launchd-kit").mkdir()
    assert _guard_paths_import(path).GUARD_PATTERNS == GUARD_PATHS_FLOOR + ("external/other/**",)


def test_part_table_is_a_loader_parameter(tmp_path):
    path = _fragment_tree(tmp_path)
    module = _guard_paths_import(path)
    (path.parent.parent / "gamma").mkdir()
    assert module._load_guard_patterns() == ("external/root/**",)
    with pytest.raises(module.Refusal, match="guard_paths_fragment_missing: gamma"):
        module._load_guard_patterns({"gamma": ("gamma",)})


def test_part_files_join_after_the_root_file_in_part_name_order(tmp_path):
    parts = {"zeta": ("zeta",), "alpha": ("alpha-a",)}
    path = _fragment_tree(
        tmp_path, fragments={"zeta": ["zeta/x"], "alpha": ["alpha-a/y", "alpha-a/x"]}, parts=parts
    )
    assert _guard_paths_import(path).GUARD_PATTERNS == GUARD_PATHS_FLOOR + (
        "external/root/**", "alpha-a/y", "alpha-a/x", "zeta/x",
    )


@pytest.mark.parametrize(
    "signals, fragments, part, signal",
    [
        pytest.param(("alpha-a",), {"beta": ["beta/x"]}, "alpha", "alpha-a", id="another-part-has-its-file"),
        pytest.param(("alpha-b",), {"beta": ["beta/x"]}, "alpha", "alpha-b", id="second-signal-only"),
        pytest.param(("beta",), {}, "beta", "beta", id="empty-folder"),
    ],
)
def test_a_present_part_without_its_file_refuses(tmp_path, signals, fragments, part, signal):
    path = _fragment_tree(tmp_path, fragments=fragments, signals=signals)
    text = _guard_refusal(path, "guard_paths_fragment_missing")
    assert text == f"guard_paths_fragment_missing: {part} ({signal} exists)"


@pytest.mark.parametrize(
    "fragments, loaded",
    [
        pytest.param({"beta": ["beta/x"]}, ("beta/x",), id="one-part-absent"),
        pytest.param({}, (), id="every-part-absent"),
    ],
)
def test_an_absent_part_is_run_without(tmp_path, fragments, loaded):
    path = _fragment_tree(tmp_path, fragments=fragments, signals=tuple(fragments))
    assert _guard_paths_import(path).GUARD_PATTERNS == GUARD_PATHS_FLOOR + ("external/root/**",) + loaded


@pytest.mark.parametrize("shape", ["dangling-symlink", "file", "other-case"])
def test_anything_at_a_signal_counts_as_present(tmp_path, shape):
    path = _fragment_tree(tmp_path)
    kit = path.parent.parent
    if shape == "dangling-symlink":
        (kit / "alpha-a").symlink_to(kit / "nowhere")
    elif shape == "file":
        (kit / "alpha-a").write_text("")
    else:
        (kit / "ALPHA-A").mkdir()
    text = _guard_refusal(path, "guard_paths_fragment_missing")
    assert text == "guard_paths_fragment_missing: alpha (alpha-a exists)"


NESTED_PARTS = {"gamma": ("g/inner",)}


def test_a_nested_signal_is_found_whatever_the_case_of_each_level(tmp_path):
    path = _fragment_tree(tmp_path, signals=("G/INNER",), parts=NESTED_PARTS)
    text = _guard_refusal(path, "guard_paths_fragment_missing")
    assert text == "guard_paths_fragment_missing: gamma (g/inner exists)"


@pytest.mark.parametrize("shape", ["parent-only", "parent-is-a-file"])
def test_a_nested_signal_needs_every_level(tmp_path, shape):
    path = _fragment_tree(tmp_path, parts=NESTED_PARTS)
    if shape == "parent-only":
        (path.parent.parent / "g").mkdir()
    else:
        (path.parent.parent / "g").write_text("")
    assert _guard_paths_import(path).GUARD_PATTERNS == GUARD_PATHS_FLOOR + ("external/root/**",)


def _fail_for(monkeypatch, owner, name, target):
    """Make `owner.name` raise PermissionError for the one path `target`."""
    real = getattr(owner, name)

    def failing(path, *args, **kwargs):
        if str(path) == str(target):
            raise PermissionError(errno.EACCES, "injected", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(owner, name, failing)


def test_a_signal_that_cannot_be_probed_counts_as_present(tmp_path, monkeypatch):
    path = _fragment_tree(tmp_path, fragments={"beta": ["beta/x"]})
    _fail_for(monkeypatch, os, "listdir", os.path.realpath(path.parent.parent))
    text = _guard_import_refusal(path, "guard_paths_fragment_missing")
    assert text == "guard_paths_fragment_missing: alpha (alpha-a exists)"


def test_a_part_file_is_read_even_when_its_part_is_absent(tmp_path):
    path = _fragment_tree(tmp_path, fragments={"alpha": ["alpha-a/x"]})
    assert "alpha-a/x" in _guard_paths_import(path).GUARD_PATTERNS


def test_a_malformed_part_file_refuses_even_when_its_part_is_absent(tmp_path):
    path = _fragment_tree(tmp_path)
    (path.parent.parent / "guard-paths.d" / "alpha.json").write_text("{")
    assert "alpha.json" in _guard_refusal(path, "guard_paths_not_json")


@pytest.mark.parametrize(
    "pattern",
    [
        "scripts/x.sh", "beta/x", "alpha-ax/y", "**/alpha-a/x", "*/x",
        "alpha-*/x", "alpha-?/x", "alpha-[a]/x",
    ],
)
def test_a_pattern_outside_its_part_refuses(tmp_path, pattern):
    path = _fragment_tree(tmp_path, fragments={"alpha": [pattern]}, signals=("alpha-a",))
    text = _guard_refusal(path, "guard_paths_fragment_outside_part")
    assert text == f"guard_paths_fragment_outside_part: alpha pattern 0 {pattern}"


@pytest.mark.parametrize("char", ["*", "?", "["], ids=["star", "question-mark", "square-bracket"])
def test_the_literal_prefix_stops_at_each_wildcard_character(tmp_path, char):
    # The signal's own name holds the character, so only the stop keeps the
    # pattern's prefix from being equal to that name.
    signal = f"gamma-{char}a"
    pattern = f"{signal}/x"
    path = _fragment_tree(tmp_path, fragments={"gamma": [pattern]}, parts={"gamma": (signal,)})
    text = _guard_refusal(path, "guard_paths_fragment_outside_part")
    assert text == f"guard_paths_fragment_outside_part: gamma pattern 0 {pattern}"


@pytest.mark.parametrize("pattern", ["alpha-a/*/x", "alpha-a/**", "alpha-a", "alpha-b/y?", "ALPHA-A/x"])
def test_a_pattern_inside_its_part_loads(tmp_path, pattern):
    path = _fragment_tree(tmp_path, fragments={"alpha": [pattern]}, signals=("alpha-a",))
    assert pattern in _guard_paths_import(path).GUARD_PATTERNS


def test_a_file_outside_its_part_s_directories_stays_guarded_when_the_part_goes(tmp_path):
    path = _fragment_tree(
        tmp_path, root=["scripts/x.sh"], fragments={"alpha": ["alpha-a/x"]}, signals=("alpha-a",)
    )
    assert _guard_paths_import(path).guard_match("scripts/x.sh") == ["scripts/x.sh"]
    kit = path.parent.parent
    (kit / "guard-paths.d" / "alpha.json").rename(tmp_path / "gone.json")
    (kit / "alpha-a").rename(tmp_path / "gone")
    assert _guard_paths_import(path).guard_match("scripts/x.sh") == ["scripts/x.sh"]


@pytest.mark.parametrize(
    "shape, reason",
    [
        ("missing", "guard_paths_dir_missing"),
        ("symlink", "guard_paths_dir_invalid"),
        ("file", "guard_paths_dir_invalid"),
    ],
)
def test_the_guard_folder_must_be_a_real_directory(tmp_path, shape, reason):
    path = _fragment_tree(tmp_path)
    folder = path.parent.parent / "guard-paths.d"
    folder.rename(tmp_path / "real-folder")
    if shape == "symlink":
        folder.symlink_to(tmp_path / "real-folder")
    elif shape == "file":
        folder.write_text("")
    assert "guard-paths.d" in _guard_refusal(path, reason)


@pytest.mark.parametrize("call", ["lstat", "listdir"])
def test_a_guard_folder_that_cannot_be_read_refuses(tmp_path, monkeypatch, call):
    path = _fragment_tree(tmp_path)
    folder = os.path.join(os.path.realpath(path.parent.parent), "guard-paths.d")
    _fail_for(monkeypatch, os, call, folder)
    assert folder in _guard_import_refusal(path, "guard_paths_dir_unreadable")


@pytest.mark.parametrize("owner, call", [(os, "lstat"), (builtins, "open")], ids=["lstat", "open"])
def test_a_part_file_that_cannot_be_read_refuses(tmp_path, monkeypatch, owner, call):
    path = _fragment_tree(tmp_path, fragments={"alpha": ["alpha-a/x"]})
    part_file = os.path.join(os.path.realpath(path.parent.parent), "guard-paths.d", "alpha.json")
    _fail_for(monkeypatch, owner, call, part_file)
    assert part_file in _guard_import_refusal(path, "guard_paths_unreadable")


def test_dot_names_in_the_guard_folder_are_skipped(tmp_path):
    path = _fragment_tree(tmp_path, fragments=FRAGMENT_FILES)
    folder = path.parent.parent / "guard-paths.d"
    (folder / ".DS_Store").write_bytes(b"\xff")
    (folder / ".hidden").mkdir()
    assert _guard_paths_import(path).GUARD_PATTERNS == GUARD_PATHS_FLOOR + (
        "external/root/**", "alpha-a/x", "beta/x",
    )


@pytest.mark.parametrize("name", ["gamma.json", "alpha.txt", "README", "Alpha.json"])
def test_an_unknown_name_in_the_guard_folder_refuses(tmp_path, name):
    path = _fragment_tree(tmp_path)
    (path.parent.parent / "guard-paths.d" / name).write_text(_guard_table("alpha-a/x"))
    text = _guard_refusal(path, "guard_paths_entry_unknown")
    assert text.startswith(f"guard_paths_entry_unknown: {name}: "), text


@pytest.mark.parametrize("shape", ["symlink", "directory"])
def test_a_part_file_that_is_no_regular_file_refuses(tmp_path, shape):
    path = _fragment_tree(tmp_path)
    entry = path.parent.parent / "guard-paths.d" / "alpha.json"
    if shape == "symlink":
        (tmp_path / "good.json").write_text(_guard_table("alpha-a/x"))
        entry.symlink_to(tmp_path / "good.json")
    else:
        entry.mkdir()
    assert "alpha.json" in _guard_refusal(path, "guard_paths_entry_invalid")


def test_a_pattern_repeated_inside_a_part_file_refuses(tmp_path):
    path = _fragment_tree(tmp_path, fragments={"alpha": ["alpha-a/x", "alpha-a/x"]})
    assert "alpha.json pattern 0" in _guard_refusal(path, "guard_paths_duplicate")


def test_a_pattern_repeated_across_files_names_both_places(tmp_path):
    path = _fragment_tree(tmp_path, root=["alpha-a/x"], fragments={"alpha": ["ALPHA-A/X"]})
    kit = Path(os.path.realpath(path.parent.parent))
    text = _guard_refusal(path, "guard_paths_duplicate")
    assert f"{kit / 'guard-paths.d' / 'alpha.json'}: pattern 0 " in text, text
    assert text.endswith(f"held by {kit / 'guard-paths.json'} pattern 0"), text


def test_a_part_file_repeating_the_code_floor_refuses_as_a_duplicate(tmp_path):
    path = _fragment_tree(tmp_path, fragments={"alpha": ["SCRIPTS/REVIEW"]})
    assert _guard_refusal(path, "guard_paths_duplicate").endswith("held by the code-held floor")


@pytest.mark.parametrize("changed", ["guard-paths.d/beta.json", "guard-path-examples.d/beta.json"])
def test_a_part_file_is_guard_tier_by_the_floor_alone(tmp_path, changed):
    module = _guard_paths_import(_fragment_tree(tmp_path, root=["external/other/**"]))
    assert module.diff_tier([changed]) == ("guard", [changed])
    assert module.guard_rename_problem(changed, "beta.json") is not None


# A change to one part file: the merge train refuses a member that holds it, and
# a design row naming it is held to the merge-path floor. Read from the shipped
# modules.
DESIGN_ROW = (
    "Row R1: change one part's guard patterns.\n"
    "Collision group: %s\n\n"
    "DESIGN:\n"
    "- Invariant: a merge never lands without both receipts on the head.\n"
    "- Observable inputs: the two receipt files and the head sha.\n"
    "- Grammar: a 40-hex head sha and one receipt per family.\n"
    "- Fail-closed default: a missing or stale receipt refuses the merge.\n"
    "DESIGN-TIER: 1\n"
)


def _shipped(monkeypatch, path):
    """One shipped module. After the test the search path and this module's own entry are
    restored; modules the loaded code imports stay loaded."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec, module = _guard_paths_module(path)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", [".keep", "beta.json"])
def test_a_part_file_change_is_guard_work(reader, name):
    path = f"guard-paths.d/{name}"
    assert reader.diff_tier([path]) == ("guard", [path])


@pytest.mark.parametrize("name", [".keep", "beta.json"])
def test_a_part_file_change_rides_no_merge_train(monkeypatch, name):
    path = f"guard-paths.d/{name}"
    train = _shipped(monkeypatch, ROOT / "scripts" / "train_pr.py")
    with pytest.raises(Exception) as caught:
        train.solo_problem([(12, {"paths": [path]})])
    assert type(caught.value).__name__ == "Refusal"
    assert str(caught.value) == f"train_member_solo_path: #12 {path}"


@pytest.mark.parametrize("name", [".keep", "beta.json"])
def test_a_part_file_change_is_held_to_the_merge_path_design_floor(monkeypatch, name):
    path = f"guard-paths.d/{name}"
    tier = _shipped(monkeypatch, ROOT / "skills" / "orchestrate" / "design_tier.py")
    with pytest.raises(tier.Refused) as caught:
        tier.assess("R1", DESIGN_ROW % path)
    assert str(caught.value) == (
        f"design_tier_below_floor: R1 (declared 1, floor 2: merge-path={path}\u2192guard-paths.d/**)"
    )


# ---------------------------------------------------------------------------
# Rule (B)'s hunk grammar and proof on a shared path, read directly
# (review_receipts.py _zero_context_diff, _parse_zero_context and
# _shared_path_problem). End to end, (b)'s patch-id and the conflict-free walk
# refuse most of these shapes first, so each rule is pinned here on its own.


def zero_context(*hunks, path="f.txt", index="index 1111111..2222222 100644"):
    header = f"diff --git a/{path} b/{path}\n{index}\n--- a/{path}\n+++ b/{path}\n"
    return (header + "".join(hunks)).encode()


def zc_hunk(old, new, removed=(), added=(), suffix=""):
    return (
        f"@@ -{old} +{new} @@{suffix}\n"
        + "".join(f"-{line}\n" for line in removed)
        + "".join(f"+{line}\n" for line in added)
    )


ZC_GOOD = zc_hunk("3", "3", ["old"], ["new"])
ZC_MARKER = "\\ No newline at end of file\n"
ZC_NOT_IN_PLACE = "is not an in-place change of a regular text file (%s)"
ZC_BAD_HEADER = "has a malformed hunk header after hunk 0"
ZC_NEITHER = "hunk 1 has a line that is neither removed nor added"
ZC_COUNTS = "hunk 1's header counts disagree with its lines"

# Each near miss of the grammar and the rule that names it.
RULE_B_GRAMMAR_NEAR_MISSES = [
    pytest.param(b"", "has no change on the path", id="empty"),
    pytest.param(zero_context(ZC_GOOD)[:-1], "does not end in a newline", id="no-final-newline"),
    pytest.param(
        zero_context(ZC_GOOD, path="g.txt"), "is not exactly one diff section for the path",
        id="other-path",
    ),
    pytest.param(
        zero_context(ZC_GOOD).replace(b"diff --git a/f.txt b/f.txt", b"diff --git f.txt f.txt"),
        "is not exactly one diff section for the path", id="no-prefix",
    ),
    pytest.param(zero_context(ZC_GOOD) + zero_context(ZC_GOOD), ZC_NEITHER, id="second-section"),
    pytest.param(
        zero_context(ZC_GOOD, index="new file mode 100644"), ZC_NOT_IN_PLACE % "new file mode 100644",
        id="new-file",
    ),
    pytest.param(
        zero_context(ZC_GOOD, index="deleted file mode 100644"),
        ZC_NOT_IN_PLACE % "deleted file mode 100644", id="deleted-file",
    ),
    pytest.param(
        b"diff --git a/f.txt b/f.txt\nold mode 100644\nnew mode 100755\n",
        ZC_NOT_IN_PLACE % "old mode 100644", id="mode-change",
    ),
    pytest.param(
        zero_context(ZC_GOOD, index="similarity index 90%"), ZC_NOT_IN_PLACE % "similarity index 90%",
        id="rename",
    ),
    pytest.param(
        zero_context(ZC_GOOD, index="index 1111111..2222222 120000"),
        ZC_NOT_IN_PLACE % "index 1111111..2222222 120000", id="symlink",
    ),
    pytest.param(
        zero_context(ZC_GOOD, index="index 1111111..2222222 160000"),
        ZC_NOT_IN_PLACE % "index 1111111..2222222 160000", id="submodule",
    ),
    pytest.param(
        zero_context(ZC_GOOD, index="index 1111111..2222222"),
        ZC_NOT_IN_PLACE % "index 1111111..2222222", id="index-without-mode",
    ),
    pytest.param(
        b"diff --git a/f.txt b/f.txt\n", ZC_NOT_IN_PLACE % "no index line", id="header-only",
    ),
    pytest.param(
        b"diff --git a/f.txt b/f.txt\nindex 1111111..2222222 100644\n"
        b"Binary files a/f.txt and b/f.txt differ\n",
        "is not an in-place text change (no ---/+++ pair for the path)", id="binary",
    ),
    pytest.param(
        b"diff --git a/f.txt b/f.txt\nindex 1111111..2222222 100644\n--- a/f.txt\n+++ b/f.txt\n",
        "has no hunk", id="no-hunk",
    ),
    pytest.param(zero_context(zc_hunk("03", "3", ["old"], ["new"])), ZC_BAD_HEADER, id="leading-zero"),
    pytest.param(zero_context(zc_hunk("x", "3", ["old"], ["new"])), ZC_BAD_HEADER, id="not-decimal"),
    pytest.param(
        zero_context(zc_hunk("\u0663", "3", ["old"], ["new"])), ZC_BAD_HEADER, id="non-ascii-digit",
    ),
    pytest.param(zero_context(zc_hunk("3,-1", "3", ["old"], ["new"])), ZC_BAD_HEADER, id="negative-count"),
    pytest.param(zero_context(zc_hunk("0", "3", ["old"], ["new"])), ZC_BAD_HEADER, id="old-line-zero"),
    pytest.param(zero_context(zc_hunk("3", "0,1", ["old"], ["new"])), ZC_BAD_HEADER, id="new-line-zero"),
    pytest.param(zero_context("@@ -3 +3\n-old\n+new\n"), ZC_BAD_HEADER, id="missing-close"),
    pytest.param(zero_context("@@ -3  +3 @@\n-old\n+new\n"), ZC_BAD_HEADER, id="extra-space"),
    pytest.param(zero_context("@@ -3 +3 @@x\n-old\n+new\n"), ZC_BAD_HEADER, id="suffix-without-space"),
    pytest.param(zero_context("@@@ -3 +3 @@@\n-old\n+new\n"), ZC_BAD_HEADER, id="combined-header"),
    pytest.param(
        zero_context("-old\n" + ZC_GOOD), "has a line before its first hunk header", id="line-before-hunk",
    ),
    pytest.param(zero_context("@@ -3 +3 @@\n-old\n ctx\n+new\n"), ZC_NEITHER, id="context-line"),
    pytest.param(zero_context(zc_hunk("3,2", "3", ["old"], ["new"])), ZC_COUNTS, id="count-mismatch"),
    pytest.param(zero_context("@@ -3,0 +3,0 @@\n"), ZC_COUNTS, id="empty-hunk"),
    pytest.param(
        zero_context("@@ -3 +3 @@\n+new\n-old\n"), "hunk 1 removes a line after adding one",
        id="removed-after-added",
    ),
    pytest.param(
        zero_context("@@ -3 +3 @@\n" + ZC_MARKER + "-old\n+new\n"),
        "hunk 1 has a misplaced no-newline marker", id="marker-first",
    ),
    pytest.param(
        zero_context("@@ -3 +3 @@\n-old\n" + ZC_MARKER + ZC_MARKER + "+new\n"),
        "hunk 1 has a misplaced no-newline marker", id="marker-twice",
    ),
    pytest.param(
        zero_context(zc_hunk("9", "9", ["b"], ["B"]), zc_hunk("3", "3", ["a"], ["A"])),
        "hunk 2 is out of order", id="out-of-order",
    ),
    pytest.param(
        zero_context(zc_hunk("3", "3", ["a"], ["A"]), zc_hunk("3,0", "4", added=["x"])),
        "hunk 2 is out of order", id="touching-hunks",
    ),
]


@pytest.mark.parametrize(("data", "rule"), RULE_B_GRAMMAR_NEAR_MISSES)
def test_rule_b_grammar_refuses_each_near_miss_by_name(reader, data, rule):
    with pytest.raises(ValueError) as caught:
        reader._parse_zero_context("f.txt", data)
    assert str(caught.value) == rule


def test_rule_b_grammar_reads_hunks_and_ignores_function_context(reader):
    data = zero_context(
        zc_hunk("3", "3", ["old"], ["new"], suffix=" def example():"),
        zc_hunk("7,0", "8", added=["inserted"]),
        zc_hunk("9,2", "9,0", removed=["gone", "also gone"]),
    )
    assert reader._parse_zero_context("f.txt", data) == [
        (3, 1, 3, 1, b"-old\n+new"),
        (7, 0, 8, 1, b"+inserted"),
        (9, 2, 9, 0, b"-gone\n-also gone"),
    ]


def test_rule_b_grammar_keeps_the_no_newline_marker_in_the_body(reader):
    data = zero_context("@@ -20 +20 @@\n-last\n" + ZC_MARKER + "+last-pr\n" + ZC_MARKER)
    marker = ZC_MARKER.encode()[:-1]
    assert reader._parse_zero_context("f.txt", data) == [
        (20, 1, 20, 1, b"-last\n" + marker + b"\n+last-pr\n" + marker),
    ]


def rule_b_repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    repo_git(repo, "init", "-q", "-b", "main")
    repo_git(repo, "config", "user.name", "Rule B Fixture")
    repo_git(repo, "config", "user.email", "rule-b@example.invalid")
    target = repo / "f.txt"
    target.write_text(LINES20)
    return repo, target, commit_all(repo, "base")


def test_rule_b_grammar_reads_what_git_prints_for_an_in_place_edit(reader, tmp_path):
    # Real `git diff -U0` output, function-context suffix included.
    repo, target, old = rule_b_repository(tmp_path)
    target.write_text("line00\n" + LINES20.replace("line10\n", "line10-pr\n"))
    new = commit_all(repo, "edit")
    data = reader._zero_context_diff(str(repo / ".git"), old, new, "f.txt")
    assert b"\n@@ -10 +11 @@ line09\n" in data, data
    assert reader._parse_zero_context("f.txt", data) == [
        (0, 0, 1, 1, b"+line00"),
        (10, 1, 11, 1, b"-line10\n+line10-pr"),
    ]


def _reshape(shape, repo, target):
    if shape == "rename":
        repo_git(repo, "mv", "f.txt", "g.txt")
    elif shape == "delete":
        repo_git(repo, "rm", "-q", "f.txt")
    elif shape == "chmod":
        target.chmod(0o755)
        repo_git(repo, "update-index", "--chmod=+x", "f.txt")
    elif shape == "binary":
        target.write_bytes(LINES20.encode() + b"\0binary\n")
    elif shape == "symlink":
        target.unlink()
        target.symlink_to("elsewhere")
    elif shape == "directory":
        target.unlink()
        target.mkdir()
        (target / "inner.txt").write_text("inner\n")
    else:
        raise AssertionError(shape)


@pytest.mark.parametrize(
    ("shape", "rule"),
    [
        ("rename", ZC_NOT_IN_PLACE % "deleted file mode 100644"),
        ("delete", ZC_NOT_IN_PLACE % "deleted file mode 100644"),
        ("chmod", ZC_NOT_IN_PLACE % "old mode 100644"),
        ("binary", "is not an in-place text change (no ---/+++ pair for the path)"),
        ("symlink", ZC_NOT_IN_PLACE % "deleted file mode 100644"),
        ("directory", ZC_NOT_IN_PLACE % "deleted file mode 100644"),
        ("unchanged", "has no change on the path"),
    ],
)
def test_rule_b_grammar_refuses_what_git_prints_for_a_reshaped_path(reader, tmp_path, shape, rule):
    repo, target, old = rule_b_repository(tmp_path)
    if shape == "unchanged":
        repo_git(repo, "commit", "-q", "--allow-empty", "-m", "unchanged")
        new = repo_git(repo, "rev-parse", "HEAD")
    else:
        _reshape(shape, repo, target)
        new = commit_all(repo, shape)
    data = reader._zero_context_diff(str(repo / ".git"), old, new, "f.txt")
    with pytest.raises(ValueError) as caught:
        reader._parse_zero_context("f.txt", data)
    assert str(caught.value) == rule


PR10 = (10, 1, 10, 1, b"-line10\n+line10-pr")


def at(hunk, start):
    """`hunk` with its old-side start moved to `start` (the new side follows)."""
    return (start, hunk[1], start + hunk[2] - hunk[0], hunk[3], hunk[4])


@pytest.mark.parametrize(
    ("main", "start"),
    [
        pytest.param([(0, 0, 1, 1, b"+line00-main")], 11, id="insertion-above"),
        pytest.param([(3, 2, 2, 0, b"-line03\n-line04")], 8, id="deletion-above"),
        pytest.param([(8, 1, 8, 1, b"-line08\n+line08-main")], 10, id="one-unchanged-line-above"),
        pytest.param([(11, 0, 12, 1, b"+line11b-main")], 10, id="one-unchanged-line-below"),
        pytest.param(
            [(0, 0, 1, 2, b"+a\n+b"), (5, 1, 7, 2, b"-line05\n+c\n+d"), (20, 1, 22, 0, b"-line20")],
            13, id="above-and-below",
        ),
    ],
)
def test_rule_b_proof_accepts_disjoint_hunks_moved_by_the_base(reader, main, start):
    assert reader._shared_path_problem([PR10], main, [at(PR10, start)]) is None


@pytest.mark.parametrize(
    ("pr", "main"),
    [
        pytest.param(PR10, (10, 1, 10, 1, b"-line10\n+line10-main"), id="same-line"),
        pytest.param(PR10, (9, 3, 9, 1, b"-line09\n-line10\n-line11\n+x"), id="overlap"),
        pytest.param(PR10, (9, 1, 9, 1, b"-line09\n+line09-main"), id="adjacent-above"),
        pytest.param(PR10, (11, 1, 11, 1, b"-line11\n+line11-main"), id="adjacent-below"),
        pytest.param(PR10, (9, 0, 10, 1, b"+x"), id="insertion-at-top-edge"),
        pytest.param(PR10, (10, 0, 11, 1, b"+x"), id="insertion-at-bottom-edge"),
        pytest.param((10, 0, 11, 1, b"+pr"), (10, 0, 11, 1, b"+main"), id="two-insertions-at-one-point"),
    ],
)
def test_rule_b_proof_refuses_conflicting_hunks(reader, pr, main):
    assert reader._shared_path_problem([pr], [main], [pr]) == (
        "the PR's hunk -%d,%d and main's hunk -%d,%d overlap or touch" % (pr[0], pr[1], main[0], main[1])
    )


def test_rule_b_proof_refuses_an_unpaired_pr_hunk(reader):
    extra = (15, 1, 15, 1, b"-line15\n+line15-pr")
    assert reader._shared_path_problem([PR10], [], [PR10, extra]) == (
        "the PR has 1 hunk(s) before the update and 2 after it"
    )
    assert reader._shared_path_problem([PR10, extra], [], [PR10]) == (
        "the PR has 2 hunk(s) before the update and 1 after it"
    )


def test_rule_b_proof_refuses_a_changed_line_count(reader):
    after = (10, 1, 10, 2, b"-line10\n+line10-pr\n+line10b-pr")
    assert reader._shared_path_problem([PR10], [], [after]) == (
        "the PR's hunk 1 changes a different number of lines after the update"
    )


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"-line10\n+line10-pR", id="added-line"),
        pytest.param(b"-line1O\n+line10-pr", id="removed-line"),
        pytest.param(b"-line10\n+line10-pr\n\\ No newline at end of file", id="no-newline-marker"),
    ],
)
def test_rule_b_proof_refuses_an_edited_pr_hunk(reader, body):
    assert reader._shared_path_problem([PR10], [], [(10, 1, 10, 1, body)]) == (
        "the PR's hunk 1 removes or adds different lines after the update"
    )


@pytest.mark.parametrize(
    ("main", "start", "expected"),
    [
        pytest.param([(0, 0, 1, 1, b"+line00-main")], 10, 11, id="shift-not-applied"),
        pytest.param([(0, 0, 1, 1, b"+line00-main")], 12, 11, id="shift-overshot"),
        pytest.param([(15, 0, 16, 1, b"+line15b-main")], 11, 10, id="base-hunk-below-moves-nothing"),
    ],
)
def test_rule_b_proof_refuses_a_pr_hunk_at_the_wrong_offset(reader, main, start, expected):
    assert reader._shared_path_problem([PR10], main, [at(PR10, start)]) == (
        "the PR's hunk 1 starts at line %d after the update, not at line %d "
        "where main's earlier hunks moved it" % (start, expected)
    )


# One example path per guard pattern: (the pattern it exemplifies, the path).
# Each path must classify as guard on its own; a mutation that deletes every
# entry covering a path turns that path's case red.
#
# The root file holds the loop's own pairs. Another part's pairs sit in
# `<part>.json` inside the folder beside it, so the loop's data does not name
# that part's files. The folder is always required; names starting with a dot
# are skipped; anything else the loader cannot read in full refuses, so no file
# is ever passed over. A missing fragment is caught by the rule that every guard
# pattern has an example.
GUARD_EXAMPLE_ROOT_FILE = "guard-path-examples.json"
GUARD_EXAMPLE_FOLDER = "guard-path-examples.d"
GUARD_EXAMPLE_PARTS = ("adapters", "jobs", "lanes", "mirror", "plumbing", "review-runner", "seats")


class GuardExamplesError(Exception):
    pass


def _guard_example_pairs(path):
    """The pairs of one example file: `{"version": 1, "examples": [[pattern, path], ...]}`."""

    def keep_keys(items):
        if len({key for key, _ in items}) != len(items):
            raise GuardExamplesError(f"guard_examples_keys_invalid: {path}: a key is repeated")
        return dict(items)

    if path.is_symlink() or not path.is_file():
        raise GuardExamplesError(f"guard_examples_not_file: {path}")
    try:
        document = json.loads(path.read_bytes().decode("utf-8"), object_pairs_hook=keep_keys)
    except ValueError as exc:
        raise GuardExamplesError(f"guard_examples_unparsed: {path}: {exc}") from exc
    if not isinstance(document, dict) or set(document) != {"version", "examples"}:
        raise GuardExamplesError(f"guard_examples_keys_invalid: {path}: expected version and examples")
    if type(document["version"]) is not int or document["version"] != 1:
        raise GuardExamplesError(f"guard_examples_version_invalid: {path}")
    examples = document["examples"]
    if examples == []:
        raise GuardExamplesError(f"guard_examples_empty: {path}")
    if not isinstance(examples, list) or not all(
        isinstance(pair, list) and len(pair) == 2 and all(isinstance(cell, str) and cell for cell in pair)
        for pair in examples
    ):
        raise GuardExamplesError(f"guard_examples_pair_invalid: {path}")
    return [tuple(pair) for pair in examples]


def load_guard_examples(root, parts=GUARD_EXAMPLE_PARTS):
    """The root file's pairs first, then each fragment's in file name order."""
    folder = root / GUARD_EXAMPLE_FOLDER
    try:
        mode = folder.lstat().st_mode
    except FileNotFoundError as exc:
        raise GuardExamplesError(f"guard_examples_folder_missing: {folder}") from exc
    if not stat.S_ISDIR(mode):
        raise GuardExamplesError(f"guard_examples_folder_not_directory: {folder}")
    known = {part + ".json" for part in parts}
    files = [root / GUARD_EXAMPLE_ROOT_FILE]
    for name in sorted(os.listdir(folder)):
        if name.startswith("."):
            continue
        if name not in known:
            raise GuardExamplesError(f"guard_examples_fragment_unknown: {folder / name}")
        files.append(folder / name)
    seen = {}
    for path in files:
        for pair in _guard_example_pairs(path):
            if pair in seen:
                raise GuardExamplesError(f"guard_examples_duplicate: {path}: {pair!r} is in {seen[pair]}")
            seen[pair] = path
    return list(seen)


GUARD_EXAMPLES = load_guard_examples(ROOT)


def _external_guard_pair(examples):
    """The one example whose path ends in /transport.py, wherever it sits."""
    matches = [pair for pair in examples if pair[1].endswith("/transport.py")]
    assert len(matches) == 1, f"expected one example that ends in /transport.py: {matches}"
    return matches[0]


EXTERNAL_GUARD_ROOT = _external_guard_pair(GUARD_EXAMPLES)[0].removesuffix("/**")
EXTERNAL_GUARD_REAL_PATHS = [
    EXTERNAL_GUARD_ROOT + "/transport.py",
    EXTERNAL_GUARD_ROOT + "/tests/test_transport.py",
]


@pytest.mark.parametrize("path", EXTERNAL_GUARD_REAL_PATHS, ids=["transport", "nested-test"])
def test_external_guard_paths_keep_real_paths_guarded(reader, path):
    assert reader.diff_tier([path]) == ("guard", [path])


@pytest.mark.parametrize(
    "path, tier",
    [
        (EXTERNAL_GUARD_ROOT + "-old/x.py", "code"),
        ("integrations/unrelated/example.py", "code"),
        ("integrations/unrelated/example.md", "docs"),
    ],
)
def test_external_guard_boundary_is_unchanged(reader, path, tier):
    assert reader.diff_tier([path]) == (tier, [] if tier == "docs" else [path])


@pytest.mark.parametrize("path", [path for _, path in GUARD_EXAMPLES])
def test_diff_tier_classifies_each_guard_pattern_example_as_guard(reader, path):
    assert reader.diff_tier([path]) == ("guard", [path])


def test_every_guard_pattern_has_an_example_it_covers(reader):
    """The examples above name every guard pattern, and each covers its example."""
    assert {pattern for pattern, _ in GUARD_EXAMPLES} == set(reader.GUARD_PATTERNS)
    for pattern, path in GUARD_EXAMPLES:
        assert pattern in reader.guard_match(path), (pattern, path)


def test_root_guard_example_first_pair_stays_first():
    # EXTERNAL_GUARD_ROOT is read from this pair by its content, so the pair
    # may sit anywhere, and there is exactly one.
    assert _external_guard_pair(GUARD_EXAMPLES) == (
        EXTERNAL_GUARD_ROOT + "/**", EXTERNAL_GUARD_ROOT + "/transport.py"
    )


def test_vendor_authority_examples(reader):
    pairs = load_guard_examples(ROOT)
    first = _guard_example_pairs(ROOT / GUARD_EXAMPLE_ROOT_FILE)[0]
    assert pairs[0] == first, "the first root pair must precede all fragments"
    for path in ("vendor-parts.json", "scripts/part_resolver.py", "scripts/check-loop-seats-vendor.py",
                 "scripts/tests/lanes-export.golden", "scripts/ci/part-suite-state.json",
                 "scripts/core-manifest.py", "scripts/check-layers.py", "layers.json",
                 "scripts/dev/build-lanes-export.py"):
        pattern = "scripts/ci/**" if path.startswith("scripts/ci/") else path
        assert (pattern, path) in pairs, path
        assert reader.diff_tier([path]) == ("guard", [path])


def test_root_guard_examples_cover_each_pattern_that_spans_parts(reader):
    # These patterns match files of any part, so the root file keeps its own
    # example of each and does not depend on a fragment being installed.
    spanning = {
        pattern for pattern in reader.GUARD_PATTERNS
        if pattern.startswith("**/") or pattern == "launchd-kit/**"
    }
    held = {pattern for pattern, _ in _guard_example_pairs(ROOT / GUARD_EXAMPLE_ROOT_FILE)}
    assert sorted(spanning - held) == [], "no root example for a pattern that spans parts"


def test_every_guard_example_file_is_guard_tier(reader):
    # Every file in the folder, and a name no part has taken.
    for name in [*sorted(os.listdir(ROOT / GUARD_EXAMPLE_FOLDER)), "example-only.json"]:
        path = f"{GUARD_EXAMPLE_FOLDER}/{name}"
        assert reader.diff_tier([path]) == ("guard", [path]), path


# Root-file pairs that name another part's file, kept where they are: this pair
# has not yet moved to its part's fragment.
GUARD_EXAMPLE_ROOT_EXCEPTIONS = {
    "skills/chart-wave/triage_wave.py": "jobs",
}


def _guard_example_misplaced(root, exceptions=GUARD_EXAMPLE_ROOT_EXCEPTIONS):
    """Pairs that sit in an example file other than their part's, by name.

    The root file belongs to the loop; `<part>.json` in the folder belongs to that part.
    A path's part is the longest `parts` key of layers.json that is the path or a folder
    above it, the same resolution check-layers.py reports with. A path no part owns is a
    problem, never skipped. Root pairs of a pattern that spans parts hold made-up paths
    and stay in the root file; the named exceptions above are the only other root pairs
    that may name another part, and an exception that no longer applies is a problem too.
    """
    parts = json.loads((root / "layers.json").read_text(encoding="utf-8"))["parts"]
    folder = root / GUARD_EXAMPLE_FOLDER
    files = [(root / GUARD_EXAMPLE_ROOT_FILE, "loop")]
    files += [(folder / name, name.removesuffix(".json")) for name in sorted(os.listdir(folder))
              if not name.startswith(".")]
    problems = []
    used = set()
    for file, owner in files:
        for pattern, path in _guard_example_pairs(file):
            if owner == "loop" and (pattern.startswith("**/") or pattern == "launchd-kit/**"):
                continue
            keys = [key for key in parts if path == key or path.startswith(key + "/")]
            if not keys:
                problems.append(f"{file.name}: {path}: no part in layers.json owns this path")
                continue
            part = parts[max(keys, key=len)]
            if part == owner:
                continue
            if owner == "loop" and exceptions.get(path) == part:
                used.add(path)
                continue
            problems.append(f"{file.name}: {path} belongs to {part}, not {owner}")
    problems += [f"exception {path} is not a misplaced root pair" for path in sorted(set(exceptions) - used)]
    return problems


def test_each_guard_example_pair_sits_in_its_parts_file():
    assert _guard_example_misplaced(ROOT) == []


# Loader cases use made-up part names.
EXAMPLE_PARTS = ("alpha", "beta")


def _example_text(*pairs, version=1):
    return json.dumps({"version": version, "examples": [list(pair) for pair in pairs]})


def _example_tree(tmp_path, fragments=()):
    (tmp_path / GUARD_EXAMPLE_ROOT_FILE).write_text(_example_text(("root/**", "root/one")))
    folder = tmp_path / GUARD_EXAMPLE_FOLDER
    folder.mkdir()
    (folder / ".keep").write_text("")
    for name, content in dict(fragments).items():
        (folder / name).write_bytes(content if isinstance(content, bytes) else content.encode())
    return folder


def _refused_examples(root, reason):
    with pytest.raises(GuardExamplesError) as caught:
        load_guard_examples(root, parts=EXAMPLE_PARTS)
    assert str(caught.value).split(":")[0] == reason, str(caught.value)


def test_guard_example_loader_reads_root_then_every_fragment(tmp_path):
    _example_tree(tmp_path, {
        "beta.json": _example_text(("b/**", "b/one")),
        "alpha.json": _example_text(("a/**", "a/one"), ("a/**", "a/two")),
        ".hidden.json": "{",
    })
    assert load_guard_examples(tmp_path, parts=EXAMPLE_PARTS) == [
        ("root/**", "root/one"), ("a/**", "a/one"), ("a/**", "a/two"), ("b/**", "b/one"),
    ]


def test_guard_example_loader_accepts_a_folder_with_no_fragment(tmp_path):
    _example_tree(tmp_path)
    assert load_guard_examples(tmp_path, parts=EXAMPLE_PARTS) == [("root/**", "root/one")]


GOOD_EXAMPLE = _example_text(("a/**", "a/one"))


@pytest.mark.parametrize("name, content, reason", [
    *[
        pytest.param(name, GOOD_EXAMPLE, "guard_examples_fragment_unknown", id="name-" + name)
        for name in ["gamma.json", "Alpha.json", "alpha.JSON", "alpha .json", "alpha.txt", "alpha"]
    ],
    pytest.param("alpha.json", "{", "guard_examples_unparsed", id="not-json"),
    pytest.param("alpha.json", "", "guard_examples_unparsed", id="no-bytes"),
    pytest.param("alpha.json", b"\xff", "guard_examples_unparsed", id="not-utf8"),
    pytest.param("alpha.json", "[]", "guard_examples_keys_invalid", id="not-object"),
    pytest.param("alpha.json", '{"version": 1}', "guard_examples_keys_invalid", id="no-examples"),
    pytest.param("alpha.json", '{"examples": [["a", "b"]]}', "guard_examples_keys_invalid", id="no-version"),
    pytest.param("alpha.json", '{"version": 1, "examples": [["a", "b"]], "x": 1}',
                 "guard_examples_keys_invalid", id="extra-key"),
    pytest.param("alpha.json", '{"version": 1, "examples": [["a", "b"]], "examples": [["c", "d"]]}',
                 "guard_examples_keys_invalid", id="repeated-key"),
    *[
        pytest.param("alpha.json", _example_text(("a", "b"), version=version),
                     "guard_examples_version_invalid", id="version-%r" % version)
        for version in [2, True, 1.0, "1"]
    ],
    pytest.param("alpha.json", _example_text(), "guard_examples_empty", id="empty-list"),
    *[
        pytest.param("alpha.json", json.dumps({"version": 1, "examples": examples}),
                     "guard_examples_pair_invalid", id=case)
        for case, examples in [
            ("examples-object", {}), ("pair-string", ["ab"]), ("pair-short", [["a"]]),
            ("pair-long", [["a", "b", "c"]]), ("cell-number", [["a", 1]]), ("cell-empty", [["", "b"]]),
        ]
    ],
    pytest.param("alpha.json", _example_text(("root/**", "root/one")),
                 "guard_examples_duplicate", id="pair-in-root"),
    pytest.param("alpha.json", _example_text(("a", "b"), ("a", "b")),
                 "guard_examples_duplicate", id="pair-twice"),
])
def test_guard_example_loader_refuses_a_fragment(tmp_path, name, content, reason):
    _example_tree(tmp_path, {name: content})
    _refused_examples(tmp_path, reason)


def test_guard_example_loader_refuses_a_pair_in_two_fragments(tmp_path):
    _example_tree(tmp_path, {"alpha.json": GOOD_EXAMPLE, "beta.json": GOOD_EXAMPLE})
    _refused_examples(tmp_path, "guard_examples_duplicate")


@pytest.mark.parametrize("kind", ["directory", "symlink"])
def test_guard_example_loader_refuses_a_fragment_that_is_not_a_file(tmp_path, kind):
    folder = _example_tree(tmp_path)
    if kind == "directory":
        (folder / "alpha.json").mkdir()
    else:
        (tmp_path / "elsewhere.json").write_text(GOOD_EXAMPLE)
        (folder / "alpha.json").symlink_to(tmp_path / "elsewhere.json")
    _refused_examples(tmp_path, "guard_examples_not_file")


@pytest.mark.parametrize("kind, reason", [
    ("missing", "guard_examples_folder_missing"),
    ("file", "guard_examples_folder_not_directory"),
    ("symlink", "guard_examples_folder_not_directory"),
])
def test_guard_example_loader_refuses_the_folder(tmp_path, kind, reason):
    (tmp_path / GUARD_EXAMPLE_ROOT_FILE).write_text(GOOD_EXAMPLE)
    folder = tmp_path / GUARD_EXAMPLE_FOLDER
    if kind == "file":
        folder.write_text("")
    elif kind == "symlink":
        (tmp_path / "real").mkdir()
        folder.symlink_to(tmp_path / "real")
    _refused_examples(tmp_path, reason)


GUARD_NORMALIZE_EXAMPLES = [
    (pattern, path) for pattern, path in GUARD_EXAMPLES
    if pattern in {
        "scripts/review_receipts.py",
        "skills/orchestrate/builder_return_check.py",
        EXTERNAL_GUARD_ROOT + "/**",
    }
]


@pytest.mark.parametrize("pattern,path", GUARD_NORMALIZE_EXAMPLES)
@pytest.mark.parametrize("spelling", ["plain", "leading-dot", "inner-dot", "double-slash", "parent"])
@pytest.mark.parametrize("upper", [False, True], ids=["written-case", "upper-case"])
def test_guard_match_normalizes_locators_and_keeps_guard_file_cell(reader, pattern, path, spelling, upper):
    first, rest = path.split("/", 1)
    located = {
        "plain": path,
        "leading-dot": "./" + path,
        "inner-dot": first + "/./" + rest,
        "double-slash": first + "//" + rest,
        "parent": first + "/" + first + "/../" + rest,
    }[spelling]
    expected = reader.guard_match(path)
    assert pattern in expected
    if upper:
        located = located.upper()
    assert reader.guard_match(located) == expected
    assert reader.tag_cell({
        "file": located, "line": 1, "reach": "owner", "breaks": "evidence", "evidence": "probed",
    }) == ("block", "guard-file")


@pytest.mark.parametrize("pattern,path", [
    pair for pair in GUARD_NORMALIZE_EXAMPLES if "**" not in pair[0].split("/")
])
@pytest.mark.parametrize("spelling", ["plain", "leading-dot", "double-slash"])
def test_guard_match_normalizes_patterns_and_returns_written_table_order(
        reader, monkeypatch, pattern, path, spelling):
    alias = ("./" + pattern).upper()
    monkeypatch.setattr(reader, "GUARD_PATTERNS", (alias, pattern))
    located = {
        "plain": path,
        "leading-dot": "./" + path,
        "double-slash": path.replace("/", "//", 1),
    }[spelling]
    assert reader.guard_match(located) == [alias, pattern]


def test_guard_match_keeps_written_pattern_when_parent_cancels_wildcard(reader, monkeypatch):
    pattern, path = next(pair for pair in GUARD_EXAMPLES if pair[0] == "jobs/*/recipe.json")
    written = pattern + "/.."
    located = path.replace(path.split("/")[1], "..", 1) + "/.."
    monkeypatch.setattr(reader, "GUARD_PATTERNS", (written,))
    # Written-with-written matches; normalization erases the path but not the glob.
    assert reader.guard_match(located) == [written]


@pytest.mark.parametrize("prefix,spelling,covered", [
    ("/", "/../", True),
    ("/", "///", True),
    ("/", "//", False),
    ("//", "//./", True),
    ("//", "///", False),
    ("../", ".././", True),
    ("../", "../../", False),
    ("../../", "../../", True),
])
def test_guard_match_preserves_posix_roots_and_leading_parents(reader, monkeypatch, prefix, spelling, covered):
    pattern, path = next(pair for pair in GUARD_EXAMPLES if pair[0] == EXTERNAL_GUARD_ROOT + "/**")
    written = prefix + pattern
    monkeypatch.setattr(reader, "GUARD_PATTERNS", (written,))
    assert reader.guard_match(spelling + path) == ([written] if covered else [])


def test_guard_match_does_not_cancel_leading_relative_parents(reader):
    assert reader.guard_match("../../scripts/review_receipts.py") == []


def test_guard_match_does_not_turn_a_nonempty_pattern_into_an_empty_match(reader, monkeypatch):
    pattern, _ = next(pair for pair in GUARD_EXAMPLES if pair[0] == "scripts/review_receipts.py")
    written = pattern + "/../.."
    monkeypatch.setattr(reader, "GUARD_PATTERNS", (written,))
    assert reader.guard_match("") == []
    assert reader.guard_match(written) == [written]


def test_guard_match_leaves_globstar_patterns_written(reader, monkeypatch):
    pattern, path = next(pair for pair in GUARD_EXAMPLES if pair[0] == EXTERNAL_GUARD_ROOT + "/**")
    written = pattern + "/../" + path.rsplit("/", 1)[1]
    monkeypatch.setattr(reader, "GUARD_PATTERNS", (written,))
    assert reader.guard_match(path) == []
    assert reader.guard_match(path.rsplit("/", 1)[0] + "/../" + path.rsplit("/", 1)[1]) == [written]


def test_guard_match_resolves_outside_unless_the_written_spelling_is_guarded(reader):
    _, path = next(pair for pair in GUARD_EXAMPLES if pair[0] == "scripts/review_receipts.py")
    assert reader.guard_match(path.rsplit("/", 1)[0] + "/../unrelated.py") == []
    # A globstar already covered the written escape: normalization cannot weaken it.
    pattern, path = next(pair for pair in GUARD_EXAMPLES if pair[0] == EXTERNAL_GUARD_ROOT + "/**")
    located = path.rsplit("/", 1)[0] + "/../../unrelated.py"
    assert pattern in reader.guard_match(located)


# Paths beside the review-gate checkers that no guard pattern covers: an exact
# path pattern names one file, so a sibling, a suffixed copy or the same name
# one folder down keeps the code tier.
@pytest.mark.parametrize(
    "path",
    [
        "skills/orchestrate/pre_seat_lint_helpers.py",
        "skills/orchestrate/builder_return_check.py.orig",
        "scripts/roll-verify.sh.bak",
        "scripts/x/roll-verify.sh",
        "scripts/mk-builder-brief.pyc",
        "scripts/merge_pr_records.py.bak",
        "scripts/x/merge_pr_runs.py",
        "skills/_lib/review_gate_extra/gate.py",
        "scripts/unrelated.py",
    ],
)
def test_near_misses_of_the_review_gate_checkers_keep_the_code_tier(reader, path):
    assert reader.guard_match(path) == []
    assert reader.diff_tier([path]) == ("code", [path])


@pytest.mark.parametrize(
    "path",
    [
        "skills/_lib/question_socket_extra.py",
        "skills/_lib/tests/test_question_socket_extra.py",
        EXTERNAL_GUARD_ROOT + "-old/x.py",
    ],
)
def test_near_misses_of_the_question_socket_homes_keep_the_code_tier(reader, path):
    assert reader.guard_match(path) == []
    assert reader.diff_tier([path]) == ("code", [path])


@pytest.mark.parametrize(
    "path",
    [
        "integrations/second-family-old/x.py",
        "integrations/second-familyx/x.py",
        "scripts/model-identity.sh.bak",
        "scripts/model-identity.py",
        "scripts/x/model-identity.sh",
        "scripts/model-identity-old.sh",
    ],
)
def test_second_family_guard_near_misses_keep_the_code_tier(reader, path):
    assert reader.guard_match(path) == []
    assert reader.diff_tier([path]) == ("code", [path])


def test_continuation_rename_to_question_socket_stays_in_the_guard_set(reader):
    assert reader.guard_rename_problem(
        "launchd-kit/continuation.py", "skills/_lib/question_socket.py"
    ) is None


# The renames that carried the ledger's import and recall verbs, with their
# tests and fixtures, out of the guarded ledger leaf. Each new path must stay
# under a guard pattern, or the review runner refuses the change's file list.
LEDGER_LEAF_CARVE_RENAMES = [
    ("skills/_lib/ledger/asks.py", "skills/_lib/ledger_import/asks.py"),
    ("skills/_lib/ledger/import_cli.py", "skills/_lib/ledger_import/import_cli.py"),
    ("skills/_lib/ledger/importer.py", "skills/_lib/ledger_import/importer.py"),
    ("skills/_lib/ledger/verbs/recall.py", "skills/_lib/recall/ledger_verb.py"),
    *[
        ("skills/_lib/ledger/tests/fixtures/" + name, "skills/_lib/tests/fixtures/ledger_import/" + name)
        for name in (
            "importer/asks.md",
            "importer/memory.md",
            "importer/queue.md",
            "importer/topics/README.md",
            "importer/topics/TEMPLATE.md",
            "importer/topics/alpha.md",
            "importer/topics/closed.md",
            "roadmaps/blocks.md",
            "roadmaps/tables.md",
            "roadmaps/wave.md",
        )
    ],
    *[
        ("skills/_lib/ledger/tests/" + name, "skills/_lib/tests/" + name)
        for name in (
            "test_asks_body_held_elections.py",
            "test_importer.py",
            "test_importer_asks_payload.py",
            "test_roadmap_import.py",
        )
    ],
    ("skills/_lib/ledger/tests/test_verb_plugins_wrapper.py", "skills/_lib/tests/test_ledger_plugins_wrapper.py"),
]


@pytest.mark.parametrize("old,new", LEDGER_LEAF_CARVE_RENAMES)
def test_ledger_leaf_carve_renames_stay_in_the_guard_set(reader, old, new):
    assert reader.guard_rename_problem(old, new) is None


def test_a_rename_out_of_the_ledger_leaf_to_an_unguarded_path_is_refused(reader):
    problem = reader.guard_rename_problem("skills/_lib/ledger/x.py", "skills/_lib/x.py")
    assert problem is not None
    assert problem.startswith("changed_files_guard_rename: skills/_lib/ledger/x.py -> skills/_lib/x.py ")


# The renames that carry job-host's shared library into jobs/_lib/ and
# launchd-kit's telemetry into scripts/adapters/telemetry/. Both old roots are
# guarded, so each new path must stay under a guard pattern.
JOB_HOST_TELEMETRY_RENAMES = [
    ("job-host/validate_recipe.py", "jobs/_lib/validate_recipe.py"),
    ("job-host/tests/test_recipes.py", "jobs/_lib/tests/test_recipes.py"),
    ("launchd-kit/telemetry/serotine_gov.py", "scripts/adapters/telemetry/serotine_gov.py"),
    (
        "launchd-kit/telemetry/hooks/serotine-gov-countersign-post-commit.sh",
        "scripts/adapters/telemetry/hooks/serotine-gov-countersign-post-commit.sh",
    ),
    ("launchd-kit/test-serotine-gov.py", "scripts/adapters/telemetry/test-serotine-gov.py"),
    (
        "launchd-kit/telemetry/fixtures/gov/valid/gov-countersign.jsonl",
        "scripts/adapters/telemetry/fixtures/gov/valid/gov-countersign.jsonl",
    ),
]


@pytest.mark.parametrize("old,new", JOB_HOST_TELEMETRY_RENAMES)
def test_job_host_and_telemetry_renames_stay_in_the_guard_set(reader, old, new):
    assert reader.guard_rename_problem(old, new) is None


# A rename from either old root to a path outside the two new homes still
# refuses: the new patterns cover only jobs/_lib/ and scripts/adapters/telemetry/.
@pytest.mark.parametrize(
    "old,new",
    [
        ("job-host/x.py", "jobs/x.py"),
        ("launchd-kit/telemetry/x.py", "scripts/adapters/x.py"),
    ],
)
def test_a_rename_out_of_job_host_or_launchd_kit_beside_the_new_homes_is_refused(reader, old, new):
    problem = reader.guard_rename_problem(old, new)
    assert problem is not None
    assert problem.startswith("changed_files_guard_rename: %s -> %s " % (old, new))


@pytest.mark.parametrize(
    "paths,expected",
    [
        (["HOOKS/x.sh"], ("guard", ["HOOKS/x.sh"])),
        (["README.MD"], ("code", ["README.MD"])),
        (["docs/harness-map/deploy.sh"], ("code", ["docs/harness-map/deploy.sh"])),
        (["scripts/lane_x/y.py"], ("code", ["scripts/lane_x/y.py"])),
        (["hooks"], ("guard", ["hooks"])),
        (["notes.txt", "LICENSE"], ("code", ["notes.txt"])),
        (["docs/a.md", "LICENSE"], ("docs", [])),
        (["sub/LICENSE"], ("code", ["sub/LICENSE"])),
        (["docs/a.md", "tool.py"], ("code", ["tool.py"])),
        (["SCRIPTS/MERGE_PR_RECORDS.PY"], ("guard", ["SCRIPTS/MERGE_PR_RECORDS.PY"])),
        (["docs/a.md", "scripts/merge_pr_records.py"], ("guard", ["scripts/merge_pr_records.py"])),
    ],
)
def test_diff_tier_grammar(reader, paths, expected):
    """Guard patterns match casefolded, docs patterns exactly; `*` stays in one segment."""
    assert reader.diff_tier(paths) == expected


# Docs are a `*.md` file or the root file named exactly LICENSE. A code-like
# LICENSE name, a LICENSE below the root, and a `.txt` file of any name are
# code: code reads .txt files (the launchd exclusion list swap-sonnet-pins.py
# reads, test fixtures), so a change to one keeps both review families.
@pytest.mark.parametrize(
    "path",
    [
        "LICENSE.py",
        "LICENSE-tool.sh",
        "LICENSE.txt",
        "sub/LICENSE",
        "scripts/dev/sonnet-pin-launchd-exclusions.txt",
        "scripts/tests/fixtures/suite-inventory/inventory.txt",
    ],
)
def test_diff_tier_reads_license_like_names_and_txt_files_as_code(reader, path):
    assert reader.diff_tier([path]) == ("code", [path])


@pytest.mark.parametrize("path", ["LICENSE", "LICENSE.md", "README.md", "docs/x.md", "docs/a.md"])
def test_diff_tier_reads_md_files_and_the_root_license_as_docs(reader, path):
    assert reader.diff_tier([path]) == ("docs", [])


@pytest.mark.parametrize(
    "paths,reason",
    [
        (["./a.md"], "changed_files_path_invalid"),
        (["/a.md"], "changed_files_path_invalid"),
        (["a//b.md"], "changed_files_path_invalid"),
        (["a/../b.md"], "changed_files_path_invalid"),
        ([""], "changed_files_path_invalid"),
        ([], "changed_files_empty"),
    ],
)
def test_diff_tier_refuses_paths_outside_the_grammar(reader, paths, reason):
    with pytest.raises(reader.Refusal) as refused:
        reader.diff_tier(paths)
    assert str(refused.value).startswith(reason + ":"), str(refused.value)


@pytest.mark.parametrize(
    "path",
    [
        "scripts/merge_pr_records.py",
        "scripts/merge_pr_runs.py",
        "scripts/merge-pr-expected-skips.guard.json",
        "scripts/merge_pr_stage8.py",
        "scripts/merge_pr_decisions.py",
        "scripts/review_records.py",
        "scripts/merge_pr_gate.py",
        "scripts/merge_pr_unrelated.py",
        "skills/_lib/review_gate/ledger_records.py",
        "skills/_lib/review_gate/gate.py",
        "skills/_lib/review_gate_loader.py",
        "scripts/check-review-gate-vendor.py",
        "scripts/check-ledger-vendor.py",
        "review-gate-vendor.pin",
    ],
)
def test_records_guard_floor(reader, path):
    required, culprits = reader.diff_tier([path])
    doc = tiered("sol", SOL, "code", files=[[path, None]])
    with pytest.raises(reader.Refusal) as refused:
        reader.refuse_below_tier(
            "sol/review-run.json", doc, "gpt", required, culprits, digest([path])
        )
    assert str(refused.value) == (
        "receipt_tier_below_diff: sol/review-run.json tier=code, "
        "the pull request's files need guard (%s)" % path
    )


@pytest.mark.parametrize(
    "requested,served,matches",
    [
        ("claude-opus-5-6", "claude-opus-5-6", True),
        ("claude-opus-5-6", "claude-opus-5-6-20261001", True),
        ("claude-opus-5-6", "anthropic/claude-opus-5-6", True),
        ("claude-opus-5-6", "claude-opus-5-6-2026100", False),
        ("claude-opus-5-6", "claude-opus-5-6-202610011", False),
        ("claude-opus-5-6", "claude-sonnet-5-6-20261001", False),
        ("claude-opus-5-6", "openai/claude-opus-5-6", False),
        ("claude-opus-5-6", "claude-opus-5-6-preview", False),
        ("openai-codex/gpt-5.6-sol", "gpt-5.6-sol", True),
        ("openai-codex/gpt-5.6-sol", "openai-codex/gpt-5.6-sol", True),
        ("openai-codex/gpt-5.6-sol", "openai/gpt-5.6-sol", True),
        ("openai-codex/gpt-5.6-sol", "gpt-5.6-sol-20261001", True),
        ("openai-codex/gpt-5.6-sol", "gpt-5.6-sol-served", False),
        ("openai-codex/gpt-5.6-sol", "gpt-5x6-sol", False),
        ("openai-codex/gpt-5.6-sol", "gpt-5.5", False),
        ("openai-codex/gpt-5.6-sol", "anthropic/gpt-5.6-sol", False),
        ("gpt-6-sol", "unverified", False),
        ("gpt-6-sol", None, False),
        ("grok-4.6", "grok-4.6", False),
    ],
)
def test_served_matches_anchors_provider_and_date(reader, requested, served, matches):
    assert reader.served_matches(requested, served) is matches


def gh_lines(pairs) -> bytes:
    return "".join(json.dumps(pair) + "\n" for pair in pairs).encode("utf-8")


def test_pr_file_list_refuses_a_rename_out_of_the_guard_set(reader):
    with pytest.raises(reader.Refusal) as refused:
        reader.pr_file_paths(gh_lines([["scripts/land.sh", "scripts/merge-pr.sh"]]), 1)
    assert str(refused.value).startswith(
        "changed_files_guard_rename: scripts/merge-pr.sh -> scripts/land.sh (the old path needs "
        "guard review and no guard pattern covers the new one"
    ), str(refused.value)
    # Allowed: the new path is covered on its own, a rename into the guard set,
    # and a rename that never touches it. Each lists the old path, then the new.
    for new, old in (
        ("scripts/merge_guard.sh", "scripts/merge-pr.sh"),
        ("hooks/x.sh", "tools/x.sh"),
        ("docs/b.md", "docs/a.md"),
    ):
        assert reader.pr_file_paths(gh_lines([[new, old]]), 1) == [old, new]


def numstat_runs(repo: Path, patch: bytes) -> tuple:
    """The forward and reverse `git apply --numstat -z` output of a patch."""
    runs = []
    for reverse in ([], ["-R"]):
        done = subprocess.run(
            ["git", "-C", str(repo), "apply", "--numstat", "-z", *reverse, "-"],
            input=patch, capture_output=True, check=True,
        )
        runs.append(done.stdout)
    return tuple(runs)


def scratch_repo(tmp_path: Path, files: dict) -> Path:
    repo = tmp_path / "numstat-repo"
    repo.mkdir(parents=True)
    git = ["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
    return repo


def staged_patch(repo: Path) -> bytes:
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    return subprocess.run(
        ["git", "-C", str(repo), "diff", "--cached", "-M", "-C", "--binary"],
        capture_output=True, check=True,
    ).stdout


def test_numstat_pairs_renames_and_refuses_one_out_of_the_guard_set(reader, tmp_path):
    # (a) A pure rename out of the guard set refuses.
    repo = scratch_repo(tmp_path / "a", {"scripts/merge-pr.sh": "echo merge\n" * 5})
    (repo / "scripts" / "merge-pr.sh").rename(repo / "scripts" / "land.sh")
    with pytest.raises(reader.Refusal) as refused:
        reader.numstat_paths(*numstat_runs(repo, staged_patch(repo)))
    assert str(refused.value).startswith(
        "changed_files_guard_rename: scripts/merge-pr.sh -> scripts/land.sh"
    ), str(refused.value)
    # (b) A pure rename elsewhere lists both names, old first.
    repo = scratch_repo(tmp_path / "b", {"docs/a.md": "line\n" * 5})
    (repo / "docs" / "a.md").rename(repo / "docs" / "b.md")
    assert reader.numstat_paths(*numstat_runs(repo, staged_patch(repo))) == ["docs/a.md", "docs/b.md"]
    # (c) An edited rename, a deletion, a creation and a mode change pair by
    # position, forward entry i with reverse entry n-1-i.
    tool = "".join("line %d\n" % n for n in range(10))
    repo = scratch_repo(
        tmp_path / "c",
        {"tool.py": tool, "gone.md": "".join("gone %d\n" % n for n in range(41)), "mode.sh": "echo\n"},
    )
    (repo / "tool.py").rename(repo / "tool2.py")
    with (repo / "tool2.py").open("a") as handle:
        handle.write("added\n")
    (repo / "gone.md").unlink()
    (repo / "new.py").write_text("new\n")
    (repo / "mode.sh").chmod(0o755)
    patch = staged_patch(repo)
    forward, reverse = numstat_runs(repo, patch)
    assert b"1\t0\ttool2.py\0" in forward and b"0\t41\tgone.md\0" in forward
    assert reader.numstat_paths(forward, reverse) == ["gone.md", "mode.sh", "new.py", "tool.py", "tool2.py"]


@pytest.mark.parametrize("value", [None, "auto", "hihg", 3, ["high"], {}])
def test_word_rank_never_raises(reader, value):
    assert reader.word_rank(value) is None


@pytest.mark.parametrize("value", [["guard"], {}])
def test_tier_of_receipt_never_raises(reader, value):
    """A tier that is not one of the three words refuses by name, whatever its type."""
    with pytest.raises(reader.Refusal) as refused:
        reader.tier_of_receipt({"tier": value})
    assert str(refused.value).startswith("receipt_tier_invalid: tier="), str(refused.value)


def test_tier_of_receipt_reads_a_missing_tier_as_docs(reader):
    assert reader.tier_of_receipt({}) == ("docs", True)
    assert reader.tier_of_receipt({"tier": "code"}) == ("code", False)


# ---------------------------------------------------------------------------
# The merge gate holds every counted receipt to the tier the pull request's
# own files need, and binds the merge to the state and list it decided on.

GUARD_FILES = [["scripts/merge-pr.sh", None]]


def body_digest(value) -> str:
    """How the gate names a body in a refusal, restated here."""
    return hashlib.sha256(json.dumps(value, ensure_ascii=True).encode("ascii")).hexdigest()


def guard_pair(rig, files=GUARD_FILES, claude=None, sol=None):
    """A tiered guard receipt from each family on `files`, with field overrides."""
    rig.set_files(files)
    rig.write("claude/review-run.json", tiered("claude-empirical", OPUS, "guard", files=files, **(claude or {})))
    rig.write("sol/review-run.json", tiered("sol", SOL, "guard", files=files, **(sol or {})))


def store_path(rig, name):
    return os.path.join(os.path.realpath(rig.store), name)


def test_tiered_guard_pair_merges(rig):
    guard_pair(rig)
    verb_ok(merge_verb(rig))


def test_every_counted_receipt_must_reach_the_files_tier(rig):
    """A4 (contract 8): a docs Claude receipt beside a guard Sol one refuses."""
    rig.set_files(GUARD_FILES)
    rig.write("claude/review-run.json", tiered("claude-empirical", SONNET, "docs", files=GUARD_FILES))
    rig.write("sol/review-run.json", tiered("sol", SOL, "guard", files=GUARD_FILES))
    verb_refused(merge_verb(rig), f"receipt_tier_below_diff: {store_path(rig, 'claude/review-run.json')} tier=docs, "
        "the pull request's files need guard (scripts/merge-pr.sh)")


def test_guard_receipt_served_by_sonnet_refuses(rig):
    """A5 (contract 9)."""
    guard_pair(rig, claude={"served_model": "claude-sonnet-5-6-20261001"})
    verb_refused(merge_verb(rig), f"receipt_tier_model_mismatch: {store_path(rig, 'claude/review-run.json')} tier=guard "
        "lane=claude-empirical served_model=claude-sonnet-5-6-20261001, requested_model='claude-opus-5-6', "
        "needs claude-opus-5-6 served, or the previous pin claude-opus-5-5 requested and served "
        f"before {CLAUDE_SUNSET_TEXT}")


@pytest.mark.parametrize("served", ["claude-opus-5-6-20261001", "anthropic/claude-opus-5-6", OPUS])
def test_guard_receipt_with_dated_opus_id_merges(rig, served):
    """A5b (contract 9b): a dated or provider-prefixed id of the tier's model counts."""
    guard_pair(rig, claude={"served_model": served})
    verb_ok(merge_verb(rig))


@pytest.mark.parametrize(
    "lane,served,reason",
    [
        ("sol", "gpt-5.5", "requested_model='openai-codex/gpt-6.1-sol', needs openai-codex/gpt-6.1-sol "
         "requested and served"),
        ("codex", "gpt-5.5", "requested_model='gpt-6.1-sol', needs gpt-6.1-sol requested and served"),
        ("codex", "gpt-5.6-sol", "requested_model='gpt-6.1-sol', needs gpt-6.1-sol requested and served"),
        ("codex", "gpt-6-sol", "requested_model='gpt-6.1-sol', needs gpt-6.1-sol requested and served"),
        ("codex", "gpt-6.1-sol", None),
    ],
)
def test_gpt_receipt_served_by_another_gpt_model_refuses(rig, lane, served, reason):
    """A5c: a GPT receipt is held to its own lane's model, requested as its lane's pin."""
    requested = SOL_PIN if lane == "sol" else CODEX
    guard_pair(rig, sol={
        "lane": lane, "served_model": served, "requested_model": requested,
        "requested_thinking": TIER_WORDS["guard"][lane],
    })
    result = merge_verb(rig)
    if reason is None:
        verb_ok(result)
    else:
        verb_refused(result, f"receipt_tier_model_mismatch: {store_path(rig, 'sol/review-run.json')} tier=guard "
            f"lane={lane} served_model={served}, {reason}")


# The sol lane's pin moved from GPT-5.6 Sol to GPT-6.1 Sol, and the codex
# lane's from GPT-6 Sol to GPT-6.1 Sol. A tiered receipt of either lane counts
# when it was requested as its lane's pin and served by it; a receipt a
# pre-switch runner wrote on the lane's own previous pin (requested exactly as
# it, served by it) counts only while the gate's clock is strictly before the
# sunset. Transition-window cases monkeypatch TRANSITION_RETIRED; the live
# table is empty between pin moves. These call the tier check directly with
# the gate's clock (gate_now) so no test depends on today's date.

BEFORE_SUNSET = SOL_SUNSET - datetime.timedelta(seconds=1)
AFTER_SUNSET = SOL_SUNSET + datetime.timedelta(days=30)
SOL_RECEIPT_PATH = "sol/review-run.json"


def tier_check(reader, monkeypatch, now, served, requested, lane="sol", retired=None):
    """Run the tier check on one tiered guard receipt at gate time `now`.

    `requested` is the receipt's requested_model, or DROP for none.
    """
    monkeypatch.setattr(reader, "gate_now", lambda: now)
    if retired is not None:
        monkeypatch.setattr(reader, "RETIRED_MODELS", retired)
    doc = tiered(lane, served, "guard", files=GUARD_FILES, requested_model=requested)
    reader.refuse_below_tier(SOL_RECEIPT_PATH, doc, "gpt", "guard", [], None)


def tier_refusal(reader, monkeypatch, now, served, requested, lane="sol", retired=None) -> str:
    with pytest.raises(reader.Refusal) as refused:
        tier_check(reader, monkeypatch, now, served, requested, lane=lane, retired=retired)
    return str(refused.value)


def mismatch(served, why, lane="sol") -> str:
    return "receipt_tier_model_mismatch: %s tier=guard lane=%s served_model=%s, %s" % (
        SOL_RECEIPT_PATH, lane, served, why,
    )


NEEDS_PIN_OR_PREVIOUS = (
    "needs openai-codex/gpt-6.1-sol requested and served, or the previous pin "
    "openai-codex/gpt-5.6-sol before 2026-11-20T00:00:00Z"
)


def test_gate_clock_is_utc_now(reader):
    """The transition reads one clock, the gate's own, in UTC."""
    before = datetime.datetime.now(datetime.timezone.utc)
    now = reader.gate_now()
    after = datetime.datetime.now(datetime.timezone.utc)
    assert now.utcoffset() == datetime.timedelta(0), now
    assert before <= now <= after, (before, now, after)


@pytest.mark.parametrize("now", [BEFORE_SUNSET, SOL_SUNSET, AFTER_SUNSET])
@pytest.mark.parametrize("served", ["gpt-6.1-sol", "openai-codex/gpt-6.1-sol", "gpt-6.1-sol-20261117"])
def test_sol_receipt_on_the_pin_counts(reader, monkeypatch, now, served):
    """Requested as the pin and served by it counts, whatever the clock reads."""
    tier_check(reader, monkeypatch, now, served, SOL_PIN)


def test_sol_pin_receipt_merges(rig):
    """End to end: a guard pair whose sol receipt is on the pin merges."""
    guard_pair(rig, sol={"served_model": "gpt-6.1-sol", "requested_model": SOL_PIN})
    verb_ok(merge_verb(rig))


@pytest.mark.parametrize("served", ["gpt-5.6-sol", "openai-codex/gpt-5.6-sol", "gpt-5.6-sol-20261001"])
def test_previous_pin_receipt_counts_before_the_sunset(reader, monkeypatch, served):
    """The receipts open pull requests hold tonight: requested and served on the previous pin."""
    tier_check(reader, monkeypatch, BEFORE_SUNSET, served, SOL_PREVIOUS, retired=TRANSITION_RETIRED)


@pytest.mark.parametrize("now", [SOL_SUNSET, AFTER_SUNSET])
def test_previous_pin_receipt_refuses_at_and_after_the_sunset(reader, monkeypatch, now):
    """At the sunset instant and after it, the previous pin no longer counts, by name."""
    assert tier_refusal(reader, monkeypatch, now, "gpt-5.6-sol", SOL_PREVIOUS, retired=TRANSITION_RETIRED) == mismatch(
        "gpt-5.6-sol",
        "requested_model='openai-codex/gpt-5.6-sol', the previous pin openai-codex/gpt-5.6-sol "
        "stopped counting at its sunset 2026-11-20T00:00:00Z",
    )


@pytest.mark.parametrize("now", [BEFORE_SUNSET, AFTER_SUNSET])
def test_requested_pin_served_by_the_previous_pin_refuses(reader, monkeypatch, now):
    """A post-switch runner writes the new id as requested; GPT-5.6 serving it never counts."""
    assert tier_refusal(reader, monkeypatch, now, "gpt-5.6-sol", SOL_PIN, retired=TRANSITION_RETIRED) == mismatch(
        "gpt-5.6-sol", "requested_model='openai-codex/gpt-6.1-sol', " + NEEDS_PIN_OR_PREVIOUS,
    )


@pytest.mark.parametrize("now", [BEFORE_SUNSET, AFTER_SUNSET])
def test_requested_previous_pin_served_by_the_pin_refuses(reader, monkeypatch, now):
    """Requested as the previous pin but served by the new one matches neither pair."""
    assert tier_refusal(reader, monkeypatch, now, "gpt-6.1-sol", SOL_PREVIOUS, retired=TRANSITION_RETIRED) == mismatch(
        "gpt-6.1-sol", "requested_model='openai-codex/gpt-5.6-sol', " + NEEDS_PIN_OR_PREVIOUS,
    )


def test_a_retired_entry_for_another_lane_gives_sol_no_transition(reader, monkeypatch):
    """Only the sol lane's own RETIRED_MODELS entry opens the transition."""
    retired = {"codex": (SOL_PREVIOUS, SOL_SUNSET_TEXT)}
    assert tier_refusal(
        reader, monkeypatch, BEFORE_SUNSET, "gpt-5.6-sol", SOL_PREVIOUS, retired=retired
    ) == mismatch(
        "gpt-5.6-sol",
        "requested_model='openai-codex/gpt-5.6-sol', needs openai-codex/gpt-6.1-sol requested and served",
    )


@pytest.mark.parametrize("served", ["gpt-6-sol", "gpt-6.2-sol", "openai-codex/gpt-6.2-sol", "gpt-6.1-sol-mini"])
@pytest.mark.parametrize("now", [BEFORE_SUNSET, AFTER_SUNSET])
def test_sol_receipt_served_by_another_sol_model_refuses(reader, monkeypatch, served, now):
    """Neighbouring Sol models never count for the sol lane, requested as the pin or not."""
    for requested in (SOL_PIN, SOL_PREVIOUS):
        assert tier_refusal(reader, monkeypatch, now, served, requested, retired=TRANSITION_RETIRED) == mismatch(
            served, "requested_model=%r, %s" % (requested, NEEDS_PIN_OR_PREVIOUS),
        )


@pytest.mark.parametrize(
    "requested",
    [DROP, None, 61, ["openai-codex/gpt-6.1-sol"], "gpt-6.1-sol", "openai/gpt-6.1-sol",
     "openai-codex/gpt-6.1-sol ", "OPENAI-CODEX/GPT-6.1-SOL", "gpt-5.6-sol", "openai-codex/gpt-5.6-sol-20261001"],
)
@pytest.mark.parametrize("served", ["gpt-6.1-sol", "gpt-5.6-sol"])
def test_sol_requested_model_must_be_a_pin_exactly(reader, monkeypatch, requested, served):
    """requested_model is compared exactly: missing, another type, another spelling refuse."""
    shown = None if requested is DROP else requested
    assert tier_refusal(reader, monkeypatch, BEFORE_SUNSET, served, requested, retired=TRANSITION_RETIRED) == mismatch(
        served, "requested_model=%r, %s" % (shown, NEEDS_PIN_OR_PREVIOUS),
    )


# The codex lane takes the sol lane's rule through the same code path: its own
# pin (CODEX, bare as the codex catalog lists it) requested and served, or its
# own previous pin (CODEX_PREVIOUS) requested and served before the sunset.

CODEX_NEEDS_PIN_OR_PREVIOUS = (
    "needs gpt-6.1-sol requested and served, or the previous pin gpt-6-sol before 2026-11-20T00:00:00Z"
)
UNPARSEABLE_SUNSETS = [
    "2026-11-20", "2026-11-20T00:00:00", "2026-11-20T00:00:00+00:00", "2026-11-20T00:00:00.000Z",
    "2026-11-20 00:00:00Z", " 2026-11-20T00:00:00Z", "2026-11-20T00:00:00z", "2026-13-40T00:00:00Z",
    "2026-11-20T0:00:00Z", "2026-11-20T00:00:00Z\n", "", None, 1795132800,
]


@pytest.mark.parametrize("now", [BEFORE_SUNSET, SOL_SUNSET, AFTER_SUNSET])
@pytest.mark.parametrize(
    "served", ["gpt-6.1-sol", "openai-codex/gpt-6.1-sol", "openai/gpt-6.1-sol", "gpt-6.1-sol-20261117"]
)
def test_codex_receipt_on_the_pin_counts(reader, monkeypatch, now, served):
    """Requested as the codex pin and served by it counts, whatever the clock reads."""
    tier_check(reader, monkeypatch, now, served, CODEX, lane="codex")


@pytest.mark.parametrize("served", ["gpt-6-sol", "openai-codex/gpt-6-sol", "gpt-6-sol-20260924"])
def test_codex_previous_pin_receipt_counts_before_the_sunset(reader, monkeypatch, served):
    """The codex receipts open pull requests hold: requested and served on the previous pin."""
    tier_check(reader, monkeypatch, BEFORE_SUNSET, served, CODEX_PREVIOUS, lane="codex", retired=TRANSITION_RETIRED)


@pytest.mark.parametrize("now", [SOL_SUNSET, AFTER_SUNSET])
def test_codex_previous_pin_receipt_refuses_at_and_after_the_sunset(reader, monkeypatch, now):
    """At the sunset instant and after it, the codex lane's previous pin no longer counts, by name."""
    assert tier_refusal(reader, monkeypatch, now, CODEX_PREVIOUS, CODEX_PREVIOUS, lane="codex", retired=TRANSITION_RETIRED) == mismatch(
        CODEX_PREVIOUS,
        "requested_model='gpt-6-sol', the previous pin gpt-6-sol stopped counting at its sunset "
        "2026-11-20T00:00:00Z",
        lane="codex",
    )


@pytest.mark.parametrize("now", [BEFORE_SUNSET, AFTER_SUNSET])
def test_codex_requested_pin_served_by_the_previous_pin_refuses(reader, monkeypatch, now):
    """A post-switch runner requests the new id; GPT-6 Sol serving it never counts."""
    assert tier_refusal(reader, monkeypatch, now, CODEX_PREVIOUS, CODEX, lane="codex", retired=TRANSITION_RETIRED) == mismatch(
        CODEX_PREVIOUS, "requested_model='gpt-6.1-sol', " + CODEX_NEEDS_PIN_OR_PREVIOUS, lane="codex",
    )


@pytest.mark.parametrize("now", [BEFORE_SUNSET, AFTER_SUNSET])
def test_codex_requested_previous_pin_served_by_the_pin_refuses(reader, monkeypatch, now):
    """Requested as the previous pin but served by the new one matches neither pair."""
    assert tier_refusal(reader, monkeypatch, now, CODEX, CODEX_PREVIOUS, lane="codex", retired=TRANSITION_RETIRED) == mismatch(
        CODEX, "requested_model='gpt-6-sol', " + CODEX_NEEDS_PIN_OR_PREVIOUS, lane="codex",
    )


@pytest.mark.parametrize("now", [BEFORE_SUNSET, AFTER_SUNSET])
@pytest.mark.parametrize(
    "served,requested",
    [("gpt-5.6-sol", SOL_PREVIOUS), ("openai-codex/gpt-5.6-sol", SOL_PREVIOUS), ("gpt-6.1-sol", SOL_PIN)],
)
def test_codex_receipt_gets_no_sol_transition(reader, monkeypatch, now, served, requested):
    """The sol lane's retired entry never serves a codex receipt, even requested as sol spells it."""
    assert tier_refusal(reader, monkeypatch, now, served, requested, lane="codex", retired=TRANSITION_RETIRED) == mismatch(
        served, "requested_model=%r, %s" % (requested, CODEX_NEEDS_PIN_OR_PREVIOUS), lane="codex",
    )


@pytest.mark.parametrize("now", [BEFORE_SUNSET, AFTER_SUNSET])
@pytest.mark.parametrize("served", ["gpt-6-sol", "openai-codex/gpt-6-sol"])
def test_sol_receipt_gets_no_codex_transition(reader, monkeypatch, now, served):
    """The codex lane's retired entry never serves a sol receipt, even requested as codex spells it."""
    assert tier_refusal(reader, monkeypatch, now, served, CODEX_PREVIOUS, retired=TRANSITION_RETIRED) == mismatch(
        served, "requested_model='gpt-6-sol', " + NEEDS_PIN_OR_PREVIOUS,
    )


@pytest.mark.parametrize(
    "served", ["gpt-5.6-sol", "gpt-6.2-sol", "openai-codex/gpt-6.2-sol", "gpt-6.1-sol-mini", "gpt-5.5", "gpt-6-luna"]
)
@pytest.mark.parametrize("now", [BEFORE_SUNSET, AFTER_SUNSET])
def test_codex_receipt_served_by_another_model_refuses(reader, monkeypatch, served, now):
    """Neighbouring GPT models never count for the codex lane, requested as its pin or not."""
    for requested in (CODEX, CODEX_PREVIOUS):
        assert tier_refusal(reader, monkeypatch, now, served, requested, lane="codex", retired=TRANSITION_RETIRED) == mismatch(
            served, "requested_model=%r, %s" % (requested, CODEX_NEEDS_PIN_OR_PREVIOUS), lane="codex",
        )


@pytest.mark.parametrize(
    "requested",
    [DROP, None, 61, ["gpt-6.1-sol"], "openai-codex/gpt-6.1-sol", "openai/gpt-6.1-sol", "gpt-6.1-sol ",
     "GPT-6.1-SOL", "gpt-6.1-sol-20261117", "openai-codex/gpt-6-sol", "gpt-6-sol-20260924", "gpt-5.6-sol"],
)
@pytest.mark.parametrize("served", ["gpt-6.1-sol", "gpt-6-sol"])
def test_codex_requested_model_must_be_a_pin_exactly(reader, monkeypatch, requested, served):
    """A codex receipt's requested_model is compared exactly: missing, another type, another spelling refuse."""
    shown = None if requested is DROP else requested
    assert tier_refusal(reader, monkeypatch, BEFORE_SUNSET, served, requested, lane="codex", retired=TRANSITION_RETIRED) == mismatch(
        served, "requested_model=%r, %s" % (shown, CODEX_NEEDS_PIN_OR_PREVIOUS), lane="codex",
    )


@pytest.mark.parametrize("sunset", UNPARSEABLE_SUNSETS)
def test_a_codex_sunset_that_does_not_parse_refuses(reader, monkeypatch, sunset):
    """A codex sunset outside the one form is never read as open."""
    retired = {"sol": (SOL_PREVIOUS, SOL_SUNSET_TEXT), "codex": (CODEX_PREVIOUS, sunset)}
    assert tier_refusal(
        reader, monkeypatch, BEFORE_SUNSET, CODEX_PREVIOUS, CODEX_PREVIOUS, lane="codex", retired=retired
    ) == mismatch(
        CODEX_PREVIOUS,
        "requested_model='gpt-6-sol', the previous pin gpt-6-sol has a sunset %r that does not parse" % (sunset,),
        lane="codex",
    )


def test_codex_pin_is_bare_gpt_6_1_sol(reader):
    """The codex lane's pin is the bare gpt-6.1-sol."""
    assert reader.MODELS["codex"] == CODEX


@pytest.mark.parametrize(
    "sunset",
    ["2026-11-20", "2026-11-20T00:00:00", "2026-11-20T00:00:00+00:00", "2026-11-20T00:00:00.000Z",
     "2026-11-20 00:00:00Z", " 2026-11-20T00:00:00Z", "2026-11-20T00:00:00z", "2026-13-40T00:00:00Z",
     "2026-11-20T0:00:00Z", "2026-11-20T00:00:00Z\n", "", None, 1795132800],
)
def test_a_sunset_that_does_not_parse_refuses(reader, monkeypatch, sunset):
    """A sunset outside the one form is never read as open."""
    assert tier_refusal(
        reader, monkeypatch, BEFORE_SUNSET, "gpt-5.6-sol", SOL_PREVIOUS, retired={"sol": (SOL_PREVIOUS, sunset)}
    ) == mismatch(
        "gpt-5.6-sol",
        "requested_model='openai-codex/gpt-5.6-sol', the previous pin openai-codex/gpt-5.6-sol "
        "has a sunset %r that does not parse" % (sunset,),
    )


def test_example_pool_baseline_picks_the_sol_pin(reader):
    """Every work-kind pick of a Sol model in the example pool baseline is the review gate's pin."""
    sys.path.insert(0, str(ROOT / "scripts" / "tests"))
    from test_lane_engine_identity import POOL_BASELINE_EXAMPLE

    shipped = json.loads(POOL_BASELINE_EXAMPLE.read_text(encoding="utf-8"))
    sol = re.compile(r"openai-codex/gpt-[0-9.]+-sol")
    picks = {model for kind in shipped["work_kinds"] for model in kind["models"] if sol.fullmatch(model)}
    assert picks == {reader.MODELS["sol"]}, (picks, reader.MODELS["sol"])
    assert reader.MODELS["sol"] == SOL_PIN
    assert SOL_PIN in {model["id"] for model in shipped["models"]}
    assert reader.MODELS["codex"] == CODEX


def test_no_retired_models_entry_has_a_past_sunset(reader):
    """I1: a stale RETIRED_MODELS sunset is live-clock state, never a lingering pin."""
    now = reader.gate_now()
    for lane, entry in reader.RETIRED_MODELS.items():
        previous, sunset_text = entry
        sunset = reader.sunset_instant(sunset_text)
        assert sunset is not None, (lane, previous, sunset_text)
        assert now < sunset, (lane, previous, sunset_text)


def test_retired_sol_id_refuses_with_live_empty_table(reader, monkeypatch):
    """A receipt served by the retired sol id refuses when RETIRED_MODELS has no unexpired entry."""
    assert tier_refusal(reader, monkeypatch, reader.gate_now(), "gpt-5.6-sol", SOL_PREVIOUS) == mismatch(
        "gpt-5.6-sol",
        "requested_model='openai-codex/gpt-5.6-sol', needs openai-codex/gpt-6.1-sol requested and served",
    )


def test_retired_codex_id_refuses_with_live_empty_table(reader, monkeypatch):
    """A receipt served by the retired codex id refuses when RETIRED_MODELS has no unexpired entry."""
    assert tier_refusal(
        reader, monkeypatch, reader.gate_now(), CODEX_PREVIOUS, CODEX_PREVIOUS, lane="codex"
    ) == mismatch(
        CODEX_PREVIOUS,
        "requested_model='gpt-6-sol', needs gpt-6.1-sol requested and served",
        lane="codex",
    )


# The Claude lane's pin is its tier's, and moved from the 5.5 models to 5.6.
# Each tier's previous pin counts, requested and served, strictly before the
# sunset. The pins and the sunset are restated here, not read from the reader.

CLAUDE_PINS = {"docs": SONNET, "code": SONNET, "guard": OPUS}
CLAUDE_PREVIOUS = {"docs": "claude-sonnet-5-5", "code": "claude-sonnet-5-5", "guard": "claude-opus-5-5"}
# Set together with review_receipts.CLAUDE_PREVIOUS_SUNSET: a past date on
# purpose, so no 5.5 receipt counts. The cases below set the gate's clock, so the
# rule around a sunset stays tested.
CLAUDE_SUNSET_TEXT = "2000-01-01T04:59:59Z"
CLAUDE_SUNSET = datetime.datetime.strptime(CLAUDE_SUNSET_TEXT, "%Y-%m-%dT%H:%M:%SZ").replace(
    tzinfo=datetime.timezone.utc
)
BEFORE_CLAUDE_SUNSET = CLAUDE_SUNSET - datetime.timedelta(seconds=1)
AFTER_CLAUDE_SUNSET = CLAUDE_SUNSET + datetime.timedelta(days=30)
CLAUDE_RECEIPT_PATH = "claude/review-run.json"


def test_previous_claude_pins_equal_the_literal_table(reader):
    assert reader.RETIRED_CLAUDE_MODELS == {
        "docs": ("claude-sonnet-5-5", CLAUDE_SUNSET_TEXT),
        "code": ("claude-sonnet-5-5", CLAUDE_SUNSET_TEXT),
        "guard": ("claude-opus-5-5", CLAUDE_SUNSET_TEXT),
    }


def claude_tier_check(reader, monkeypatch, now, tier, served, requested):
    """Run the tier check on one Claude receipt of `tier`, on files that need `tier`, at gate time `now`."""
    monkeypatch.setattr(reader, "gate_now", lambda: now)
    doc = tiered("claude-empirical", served, tier, requested_model=requested)
    reader.refuse_below_tier(CLAUDE_RECEIPT_PATH, doc, "claude", tier, [], None)


def claude_tier_refusal(reader, monkeypatch, now, tier, served, requested) -> str:
    with pytest.raises(reader.Refusal) as refused:
        claude_tier_check(reader, monkeypatch, now, tier, served, requested)
    return str(refused.value)


def claude_mismatch(tier, served, why) -> str:
    return "receipt_tier_model_mismatch: %s tier=%s lane=claude-empirical served_model=%s, %s" % (
        CLAUDE_RECEIPT_PATH, tier, served, why,
    )


def claude_needs(tier, requested) -> str:
    return "requested_model=%r, needs %s served, or the previous pin %s requested and served before %s" % (
        requested, CLAUDE_PINS[tier], CLAUDE_PREVIOUS[tier], CLAUDE_SUNSET_TEXT,
    )


@pytest.mark.parametrize("now", [BEFORE_CLAUDE_SUNSET, CLAUDE_SUNSET, AFTER_CLAUDE_SUNSET])
@pytest.mark.parametrize("tier", ["docs", "code", "guard"])
def test_claude_receipt_on_its_tier_pin_counts(reader, monkeypatch, now, tier):
    """A 5.6 receipt counts at its tier, whatever the clock reads."""
    claude_tier_check(reader, monkeypatch, now, tier, CLAUDE_PINS[tier], CLAUDE_PINS[tier])


@pytest.mark.parametrize("spelling", ["%s", "anthropic/%s", "%s-20261001"])
@pytest.mark.parametrize("tier", ["docs", "code", "guard"])
def test_claude_previous_pin_receipt_counts_before_the_sunset(reader, monkeypatch, tier, spelling):
    """With the gate's clock before the sunset, a 5.5 receipt counts up to the last second."""
    previous = CLAUDE_PREVIOUS[tier]
    claude_tier_check(reader, monkeypatch, BEFORE_CLAUDE_SUNSET, tier, spelling % previous, previous)


@pytest.mark.parametrize("now", [CLAUDE_SUNSET, AFTER_CLAUDE_SUNSET])
@pytest.mark.parametrize("tier", ["docs", "code", "guard"])
def test_claude_previous_pin_receipt_refuses_at_and_after_the_sunset(reader, monkeypatch, tier, now):
    """At the sunset instant and after it, a 5.5 receipt no longer counts, by name."""
    previous = CLAUDE_PREVIOUS[tier]
    assert claude_tier_refusal(reader, monkeypatch, now, tier, previous, previous) == claude_mismatch(
        tier, previous, "requested_model=%r, the previous pin %s stopped counting at its sunset %s" % (
            previous, previous, CLAUDE_SUNSET_TEXT),
    )


@pytest.mark.parametrize("tier,other", [("docs", "guard"), ("code", "guard"), ("guard", "docs"), ("guard", "code")])
def test_claude_previous_pin_of_another_tier_refuses(reader, monkeypatch, tier, other):
    """Before the sunset, a 5.5 receipt still never counts at a tier whose previous pin it is not."""
    served = CLAUDE_PREVIOUS[other]
    assert claude_tier_refusal(reader, monkeypatch, BEFORE_CLAUDE_SUNSET, tier, served, served) == claude_mismatch(
        tier, served, claude_needs(tier, served),
    )


@pytest.mark.parametrize("tier", ["docs", "code", "guard"])
def test_claude_previous_pin_must_be_requested_exactly(reader, monkeypatch, tier):
    """Served by the previous pin but requested as anything else refuses, before the sunset."""
    previous = CLAUDE_PREVIOUS[tier]
    for requested in (DROP, None, 55, [previous], CLAUDE_PINS[tier], "anthropic/" + previous,
                      previous + "-20261001", previous + " ", previous.upper()):
        shown = None if requested is DROP else requested
        assert claude_tier_refusal(
            reader, monkeypatch, BEFORE_CLAUDE_SUNSET, tier, previous, requested
        ) == claude_mismatch(tier, previous, claude_needs(tier, shown))


@pytest.mark.parametrize("served", ["claude-opus-5", "claude-opus-5-4", "claude-opus-5-7", "claude-opus-5-5-preview",
                                    "claude-opus-5-6-preview", "openai/claude-opus-5-5", None])
def test_claude_receipt_served_by_another_model_refuses(reader, monkeypatch, served):
    """No model but the two pins counts, requested as either pin."""
    for requested in (CLAUDE_PINS["guard"], CLAUDE_PREVIOUS["guard"]):
        assert claude_tier_refusal(
            reader, monkeypatch, BEFORE_CLAUDE_SUNSET, "guard", served, requested
        ) == claude_mismatch("guard", served, claude_needs("guard", requested))


@pytest.mark.parametrize("sunset", ["2026-12-25", "2026-12-24T23:59:59-05:00", "2026-12-25T04:59:59z",
                                    "2026-12-25 04:59:59Z", "2026-13-25T04:59:59Z", "", None])
def test_a_claude_sunset_that_does_not_parse_refuses(reader, monkeypatch, sunset):
    """A Claude sunset outside the one form is never read as open."""
    previous = CLAUDE_PREVIOUS["guard"]
    monkeypatch.setattr(reader, "RETIRED_CLAUDE_MODELS", {"guard": (previous, sunset)})
    assert claude_tier_refusal(
        reader, monkeypatch, BEFORE_CLAUDE_SUNSET, "guard", previous, previous
    ) == claude_mismatch("guard", previous, "requested_model=%r, the previous pin %s has a sunset %r that does not parse" % (
        previous, previous, sunset))


def test_a_claude_tier_without_a_retired_entry_refuses_the_previous_pin(reader, monkeypatch):
    """With no entry for the receipt's tier, only the tier's pin counts, even beside other tiers' entries."""
    previous = CLAUDE_PREVIOUS["code"]
    monkeypatch.setattr(reader, "RETIRED_CLAUDE_MODELS", {"docs": (previous, CLAUDE_SUNSET_TEXT)})
    assert claude_tier_refusal(
        reader, monkeypatch, BEFORE_CLAUDE_SUNSET, "code", previous, previous
    ) == claude_mismatch("code", previous, "needs claude-sonnet-5-6")


# A receipt with no tier names no tier's pin, so it is held to one rule: served
# by any tier's previous Claude pin, it counts only before that pin's sunset.

TIERLESS_PREVIOUS = [
    (spelling % previous, previous)
    for previous in ("claude-sonnet-5-5", "claude-opus-5-5")
    for spelling in ("%s", "%s-20261001", "anthropic/%s")
]


def tierless_check(reader, monkeypatch, now, lane, served, **fields):
    """Run the tier check on one receipt with no tier, on files that need docs, at gate time `now`."""
    monkeypatch.setattr(reader, "gate_now", lambda: now)
    doc = receipt(lane, served)
    doc.update(fields)
    assert "tier" not in doc
    fam = "claude" if lane == "claude-empirical" else "gpt"
    reader.refuse_below_tier(CLAUDE_RECEIPT_PATH, doc, fam, "docs", [], None)


def tierless_refusal(reader, monkeypatch, now, served, **fields) -> str:
    with pytest.raises(reader.Refusal) as refused:
        tierless_check(reader, monkeypatch, now, "claude-empirical", served, **fields)
    return str(refused.value)


def tierless_mismatch(served, previous, why) -> str:
    return (
        "receipt_tier_model_mismatch: %s tier=docs (tier missing, read as docs) served_model=%s, "
        "the previous pin %s %s" % (CLAUDE_RECEIPT_PATH, served, previous, why)
    )


@pytest.mark.parametrize("served,previous", TIERLESS_PREVIOUS)
def test_tierless_previous_claude_pin_refuses_at_and_after_the_sunset(reader, monkeypatch, served, previous):
    """At the sunset instant and after it, a 5.5 receipt with no tier no longer counts, in any spelling."""
    for now in (CLAUDE_SUNSET, AFTER_CLAUDE_SUNSET):
        assert tierless_refusal(reader, monkeypatch, now, served) == tierless_mismatch(
            served, previous, "stopped counting at its sunset " + CLAUDE_SUNSET_TEXT,
        )


@pytest.mark.parametrize("served,previous", TIERLESS_PREVIOUS)
def test_tierless_previous_claude_pin_counts_before_the_sunset(reader, monkeypatch, served, previous):
    """One second before the sunset a 5.5 receipt with no tier still counts, in any spelling."""
    tierless_check(reader, monkeypatch, BEFORE_CLAUDE_SUNSET, "claude-empirical", served)


@pytest.mark.parametrize("requested", ["claude-sonnet-5-5", "claude-sonnet-5-6", None, 55])
def test_tierless_receipt_requested_model_is_not_read(reader, monkeypatch, requested):
    """What a receipt with no tier requested neither saves nor sinks it."""
    served = "claude-sonnet-5-5"
    tierless_check(reader, monkeypatch, BEFORE_CLAUDE_SUNSET, "claude-empirical", served, requested_model=requested)
    tierless_check(reader, monkeypatch, AFTER_CLAUDE_SUNSET, "claude-empirical", SONNET, requested_model=requested)
    assert tierless_refusal(
        reader, monkeypatch, AFTER_CLAUDE_SUNSET, served, requested_model=requested
    ) == tierless_mismatch(served, served, "stopped counting at its sunset " + CLAUDE_SUNSET_TEXT)


@pytest.mark.parametrize(
    "lane,served",
    [("claude-empirical", SONNET), ("claude-empirical", OPUS), ("claude-empirical", "anthropic/" + OPUS),
     ("claude-empirical", "claude-opus-5-4"), ("sol", "gpt-5.6-sol"), ("codex", CODEX)],
)
def test_tierless_receipt_on_another_model_still_counts(reader, monkeypatch, lane, served):
    """Only a previous Claude pin is refused: a current, older or GPT model counts with no tier, as before."""
    for now in (BEFORE_CLAUDE_SUNSET, CLAUDE_SUNSET, AFTER_CLAUDE_SUNSET):
        tierless_check(reader, monkeypatch, now, lane, served)


@pytest.mark.parametrize("sunset", ["2026-12-25", "2026-12-24T23:59:59-05:00", "2026-12-25T04:59:59z",
                                    "2026-12-25 04:59:59Z", "2026-13-25T04:59:59Z", "", None])
def test_a_sunset_that_does_not_parse_refuses_a_tierless_receipt(reader, monkeypatch, sunset):
    """A sunset outside the one form is never read as open for a receipt with no tier either."""
    previous = CLAUDE_PREVIOUS["guard"]
    monkeypatch.setattr(reader, "RETIRED_CLAUDE_MODELS", {"guard": (previous, sunset)})
    assert tierless_refusal(reader, monkeypatch, BEFORE_CLAUDE_SUNSET, previous) == tierless_mismatch(
        previous, previous, "has a sunset %r that does not parse" % (sunset,),
    )


@pytest.mark.parametrize("served,previous", TIERLESS_PREVIOUS)
def test_tierless_previous_claude_pin_does_not_merge(rig, served, previous):
    """End to end on the gate's own clock: a docs change with a tierless 5.5 receipt does not merge."""
    rig.write("claude/review-run.json", receipt("claude-empirical", served))
    rig.write("sol/review-run.json", receipt("sol", SOL))
    verb_refused(merge_verb(rig), f"receipt_tier_model_mismatch: {store_path(rig, 'claude/review-run.json')} tier=docs "
        f"(tier missing, read as docs) served_model={served}, the previous pin {previous} stopped counting at its "
        f"sunset {CLAUDE_SUNSET_TEXT}")


def test_unverified_gpt_receipt_refuses_by_family(rig):
    """A5d: `unverified` never counts, tier or no tier."""
    guard_pair(rig, sol={"lane": "codex", "served_model": "unverified", "requested_thinking": "high"})
    verb_refused(merge_verb(rig), f"receipt_family_unrecognised: {store_path(rig, 'sol/review-run.json')}")


@pytest.mark.parametrize("word,merges", [("high", False), ("xhigh", True), ("max", True)])
def test_gpt_receipt_thinking_below_its_tier_refuses(rig, word, merges):
    """A6 (contract 10): a guard Sol receipt needs xhigh or higher."""
    guard_pair(rig, sol={"requested_thinking": word})
    result = merge_verb(rig)
    if merges:
        verb_ok(result)
    else:
        verb_refused(result, f"receipt_tier_thinking_below: {store_path(rig, 'sol/review-run.json')} tier=guard lane=sol "
            f"requested_thinking='{word}', needs xhigh or higher")


@pytest.mark.parametrize("lane,merges", [("codex", True), ("sol", False)])
def test_codex_receipt_is_held_to_the_codex_word(rig, lane, merges):
    """A6b: `high` is the guard word for Codex, not for Sol."""
    model = CODEX if lane == "codex" else SOL
    requested = CODEX if lane == "codex" else SOL_PIN
    guard_pair(rig, sol={"lane": lane, "served_model": model, "requested_model": requested, "requested_thinking": "high"})
    result = merge_verb(rig)
    if merges:
        verb_ok(result)
    else:
        verb_refused(result, "receipt_tier_thinking_below:")


@pytest.mark.parametrize("word,merges", [("medium", False), ("high", True), ("max", True)])
def test_claude_receipt_effort_below_its_tier_refuses(rig, word, merges):
    """A6c: a guard Claude receipt needs effort high or higher."""
    guard_pair(rig, claude={"requested_effort": word})
    result = merge_verb(rig)
    if merges:
        verb_ok(result)
    else:
        verb_refused(result, f"receipt_tier_effort_below: {store_path(rig, 'claude/review-run.json')} tier=guard "
            f"requested_effort='{word}', needs high or higher")


UNRANKED = [DROP, None, "auto", "hihg", 5, ["xhigh"]]
UNRANKED_IDS = ["missing", "null", "auto", "misspelt", "number", "list"]


@pytest.mark.parametrize("value", UNRANKED, ids=UNRANKED_IDS)
def test_gpt_receipt_with_an_unranked_thinking_value_refuses_by_name(rig, value):
    """A6d: an unranked thinking value refuses by name; the reader never dies."""
    guard_pair(rig, sol={"requested_thinking": value})
    result = merge_verb(rig)
    shown = repr(None if value is DROP else value)
    verb_refused(result, f"receipt_tier_thinking_below: {store_path(rig, 'sol/review-run.json')} tier=guard lane=sol "
        f"requested_thinking={shown} (not a ranked word), needs xhigh or higher")
    assert "evaluator_failed" not in result.stdout


@pytest.mark.parametrize("value", UNRANKED, ids=UNRANKED_IDS)
def test_claude_receipt_with_an_unranked_effort_value_refuses_by_name(rig, value):
    """A6e: the same on a Claude receipt's effort."""
    guard_pair(rig, claude={"requested_effort": value})
    result = merge_verb(rig)
    shown = repr(None if value is DROP else value)
    verb_refused(result, f"receipt_tier_effort_below: {store_path(rig, 'claude/review-run.json')} tier=guard "
        f"requested_effort={shown} (not a ranked word), needs high or higher")
    assert "evaluator_failed" not in result.stdout


def test_receipt_without_a_tier_reads_as_docs(rig):
    """A7 (contract 11): legacy receipts merge a docs PR and refuse a code PR."""
    rig.both()
    verb_ok(merge_verb(rig))
    rig.set_files([["tool.py", None]])
    verb_refused(merge_verb(rig), f"receipt_tier_below_diff: {store_path(rig, 'claude/review-run.json')} tier=docs "
        "(tier missing, read as docs), the pull request's files need code (tool.py)")


@pytest.mark.parametrize("tier", ["GUARD", None, 2, ["guard"]], ids=["upper-case", "null", "number", "list"])
def test_receipt_with_an_unknown_tier_value_refuses(rig, tier):
    """A7b: a tier that is not one of the three words is not legacy, and nothing raises."""
    rig.write("claude/review-run.json", tiered("claude-empirical", SONNET, "docs", tier=tier))
    rig.write("sol/review-run.json", tiered("sol", SOL, "docs"))
    result = merge_verb(rig)
    verb_refused(result, f"receipt_tier_invalid: {store_path(rig, 'claude/review-run.json')} tier={tier!r}")
    assert "evaluator_failed" not in result.stdout


@pytest.mark.parametrize("value", ["0" * 64, DROP], ids=["other-list", "missing"])
def test_changed_files_digest_must_match_the_gates(rig, value):
    """A8 (contract 12): a tiered receipt names the digest of the list the gate read."""
    guard_pair(rig, claude={"changed_files_sha256": value})
    shown = repr(None if value is DROP else value)
    verb_refused(merge_verb(rig), f"receipt_changed_files_mismatch: {store_path(rig, 'claude/review-run.json')} "
        f"changed_files_sha256={shown}, the pull request's files hash to {digest(['scripts/merge-pr.sh'])}")


def test_gate_digest_sorts_reversed_paths_nul_terminated(rig):
    """A8b: gh order does not matter; the digest is of the sorted, NUL-terminated paths."""
    files = [["z/b.md", None], ["a/a.md", None]]
    rig.set_files(files)
    assert digest(["z/b.md", "a/a.md"]) == hashlib.sha256(b"a/a.md\0z/b.md\0").hexdigest()
    rig.write("claude/review-run.json", tiered("claude-empirical", SONNET, "docs", files=files))
    rig.write("sol/review-run.json", tiered("sol", SOL, "docs", files=files))
    verb_ok(merge_verb(rig))


COMPARE_ENDPOINT = f"repos/example/repo/compare/{'c' * 40}...{SHA}"
FILES_ARGV = ["api", "--jq", ".files[] | [.filename, .previous_filename] | tojson", COMPARE_ENDPOINT]


def file_reads(rig):
    """The gh calls that fetched a file list (every api read but the state and base reads and
    the direct path's run-check reads)."""
    return [call for call in rig.calls()
            if call[:1] == ["api"] and call[1:2] != ["graphql"] and call not in base_reads(rig)
            and call not in run_check_reads(rig)]


RUN_CHECK_READ = re.compile(
    r"repos/[^/]+/[^/]+/(issues/[0-9]+/timeline\?|actions/runs\?|actions/runs/[0-9]+/jobs\?|pulls\?|pulls/[0-9]+$)"
)


def run_check_reads(rig):
    """The gh calls the run check made: READY, the runs, their jobs and the head-branch list."""
    return [call for call in rig.calls()
            if call[:1] == ["api"] and any(RUN_CHECK_READ.match(arg) for arg in call)]


def base_reads(rig):
    """The gh calls the base check made: a bare `gh api` of a branch...sha comparison."""
    return [call for call in rig.calls()
            if len(call) == 2 and call[0] == "api" and BASE_READ.fullmatch(call[1])]


BASE_READ = re.compile(r"repos/[^/]+/[^/]+/compare/.+\.\.\.[0-9a-f]{40}")


@pytest.mark.parametrize("listed,merges", [(150, True), (100, False)], ids=["whole", "short"])
def test_comparison_file_list_must_match_changed_files(rig, listed, merges):
    """A9 (contract 17): both fetches read the comparison, whose list must match changedFiles."""
    rig.both()
    rig.set_files([[f"docs/f{n}.md", None] for n in range(listed)])
    rig.set_pr(changed=150)
    result = merge_verb(rig)
    if merges:
        verb_ok(result)
    else:
        verb_refused(result, "pr_files_count_mismatch: gh listed 100 file(s), the pull request reports changedFiles=150")


def test_gate_compares_read_1s_base_oid_and_head_oid(rig):
    """A9b: the comparison is of read 1's baseRefOid and headRefOid, never the
    pull request's files endpoint."""
    rig.set_pr(base_oid="e" * 40)
    result = run_program(rig, "review_receipts.py", ["compare", "example", "repo"],
                         stdin=(rig.dir / "state.json").read_text())
    assert (result.returncode, result.stdout) == (0, f"repos/example/repo/compare/{'e' * 40}...{SHA}\n")


@pytest.mark.parametrize("listed,changed", [(300, 300), (301, 301)], ids=["at-cap", "past-cap"])
def test_comparison_at_its_file_cap_refuses_at_the_gate(rig, listed, changed):
    """A9c: a list at the comparison's 300-file cap may be cut short, so it refuses by the
    runner's name even when it matches changedFiles."""
    rig.both()
    rig.set_files([[f"docs/f{n}.md", None] for n in range(listed)])
    rig.set_pr(changed=changed)
    verb_refused(merge_verb(rig), "compare_files_capped: the comparison lists 300 files, its cap of 300; the list may be truncated")


@pytest.fixture
def runner(monkeypatch, rig):
    """scripts/review's own file-list read, loaded from beside SCRIPT, against the rig's gh."""
    from importlib.machinery import SourceFileLoader

    loader = SourceFileLoader("review_runner_under_test", str(SCRIPT.parent / "review"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    monkeypatch.setenv("PATH", f"{rig.bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("MERGE_TEST_DIR", str(rig.dir))
    return module


def test_runner_and_gate_hash_the_same_comparison_alike(rig, runner):
    """A9d: for one unchanged pull request (a rename included) the runner reads the same
    comparison as the gate, and the digest it writes into a receipt is the gate's."""
    files = [["docs/new.md", "docs/old.md"], ["tool.py", None]]
    rig.set_files(files)
    reader = runner.receipt_reader()
    head_paths, paths = runner.changed_files(
        reader, pr=URL, pr_number="7", worktree=rig.dir, reviewed_head=SHA,
        patch_bytes=None, diff_bytes=None, dry_run=False,
    )
    assert head_paths == paths
    assert sorted(paths) == ["docs/new.md", "docs/old.md", "tool.py"]
    runner_digest = reader.files_digest(paths)
    runner_reads = file_reads(rig)
    assert runner_reads == [FILES_ARGV]
    (rig.dir / "gh.log").unlink()
    (rig.dir / "events.log").unlink()
    rig.write("claude/review-run.json", tiered("claude-empirical", SONNET, "code", files=files,
                                               changed_files_sha256=runner_digest))
    rig.write("sol/review-run.json", tiered("sol", SOL, "code", files=files,
                                            changed_files_sha256=runner_digest))
    verb_ok(merge_verb(rig))


def test_renamed_file_counts_by_its_old_path(rig):
    """A11: a rename's previous filename sets the tier too."""
    rig.both()
    rig.set_files([["docs/x.md", "tool.py"]])
    verb_refused(merge_verb(rig), f"receipt_tier_below_diff: {store_path(rig, 'claude/review-run.json')} tier=docs "
        "(tier missing, read as docs), the pull request's files need code (tool.py)")


def test_receipts_are_read_in_name_order_whatever_the_listing_order(rig, reader, monkeypatch):
    """A11b: the walk is sorted, so a refusal names the same receipt on every filesystem."""
    rig.both()
    real_walk = os.walk

    def reversed_walk(*args, **kwargs):
        for root, dirs, files in real_walk(*args, **kwargs):
            dirs.reverse()
            files.reverse()
            yield root, dirs, files

    monkeypatch.setattr(reader.os, "walk", reversed_walk)
    monkeypatch.setenv("TMPDIR", str(rig.tmp))
    paths = [path for path, _ in reader.collect(str(rig.store))]
    assert paths == [store_path(rig, "claude/review-run.json"), store_path(rig, "sol/review-run.json")]


MKTEMP_SHIM = """#!/usr/bin/env bash
count_file="$MERGE_TEST_DIR/mktemp.count"
count=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
printf '%s' "$count" > "$count_file"
if [ "$count" = "${MKTEMP_FAIL_CALL:-0}" ]; then
  exit 1
fi
exec /usr/bin/mktemp "$@"
"""


@pytest.mark.parametrize("case", ["success", "refusal", "mktemp-1", "mktemp-2"])
def test_file_list_temp_files_are_removed(rig, case):
    """A12: every temp file is removed on every exit, and one that cannot be made is refused by name."""
    shim = rig.bindir / "mktemp"
    shim.write_text(MKTEMP_SHIM)
    shim.chmod(0o755)
    env = {}
    if case == "refusal":
        stub_entry(rig, rc=2, stdout="", stderr="receipt_missing: no receipt\n")
    else:
        stub_entry(rig)
    if case.startswith("mktemp-"):
        env = {"MKTEMP_FAIL_CALL": case[-1]}
    result = rig.run(extra_env=env)
    if case == "success":
        assert result.returncode == 0, (result.stdout, result.stderr)
    elif case == "refusal":
        refused(result, rig, "receipt_missing")
    else:
        refused(result, rig, "temp_file_unavailable: mktemp failed")
        assert rig.calls() == []
    assert sorted(os.listdir(rig.tmp)) == []


def edited_state(rig, edit):
    doc = json.loads((rig.dir / "state.json").read_text())
    edit(doc)
    (rig.dir / "state.json").write_text(json.dumps(doc))


def pull(doc):
    return doc["data"]["repository"]["pullRequest"]


@pytest.mark.parametrize(
    "case,reason",
    [
        ("no-changedFiles", "pr_view_unparseable"),
        ("no-baseRefName", "pr_view_unparseable"),
        ("no-baseRefOid", "pr_view_unparseable"),
        ("no-defaultBranchRef", "pr_view_unparseable"),
        ("no-headRefOid", "pr_view_unparseable"),
        ("errors", "pr_view_unparseable"),
        ("baseRefOid-not-hex", "pr_view_unparseable"),
        ("draft-not-bool", "pr_view_unparseable"),
        ("default-empty", "repo_default_branch_unresolved"),
        ("default-space", "repo_default_branch_unresolved"),
    ],
)
def test_state_without_a_required_field_refuses(rig, case, reason):
    """A14: read 1 must carry every field, each of its type."""
    rig.both()
    edits = {
        "no-changedFiles": lambda d: pull(d).pop("changedFiles"),
        "no-baseRefName": lambda d: pull(d).pop("baseRefName"),
        "no-baseRefOid": lambda d: pull(d).pop("baseRefOid"),
        "no-defaultBranchRef": lambda d: d["data"]["repository"].pop("defaultBranchRef"),
        "no-headRefOid": lambda d: pull(d).pop("headRefOid"),
        "errors": lambda d: d.update(errors=[{"message": "rate limited"}]),
        "baseRefOid-not-hex": lambda d: pull(d).update(baseRefOid="C" * 40),
        "draft-not-bool": lambda d: pull(d).update(isDraft=0),
        "default-empty": lambda d: d["data"]["repository"].update(defaultBranchRef={"name": ""}),
        "default-space": lambda d: d["data"]["repository"].update(defaultBranchRef={"name": "ma in"}),
    }
    edited_state(rig, edits[case])
    result = merge_verb(rig)
    verb_refused(result, reason)
    assert "evaluator_failed" not in result.stdout


def test_repeated_filename_refuses_before_classifying(rig):
    """A19."""
    rig.both()
    rig.set_files([["notes.md", None], ["notes.md", None]])
    verb_refused(merge_verb(rig), "pr_files_unresolved: line 2 repeats filename notes.md (first on line 1)")


@pytest.mark.parametrize(
    "lane,reason",
    [
        (DROP, "receipt_tier_lane_invalid: {path} tier=guard lane=None, needs lane claude-empirical"),
        (None, "receipt_tier_lane_invalid: {path} tier=guard lane=None, needs lane claude-empirical"),
        ("sol", "receipt_lane_family_mismatch: {path} lane=sol"),
        ("codex", "receipt_lane_family_mismatch: {path} lane=codex"),
        ("claude-empirical", None),
    ],
    ids=["missing", "null", "sol", "codex", "claude-empirical"],
)
def test_tiered_claude_receipt_must_name_the_claude_lane(rig, lane, reason):
    """A20: a tiered Claude receipt comes from the Claude lane."""
    guard_pair(rig, claude={"lane": lane})
    result = merge_verb(rig)
    if reason is None:
        verb_ok(result)
    else:
        verb_refused(result, reason.format(path=store_path(rig, "claude/review-run.json")))


@pytest.mark.parametrize("lane", [DROP, None], ids=["missing", "null"])
def test_tiered_gpt_receipt_must_name_a_gpt_lane(rig, lane):
    """A20b."""
    guard_pair(rig, sol={"lane": lane})
    result = merge_verb(rig)
    verb_refused(result, f"receipt_tier_lane_invalid: {store_path(rig, 'sol/review-run.json')} tier=guard lane=None, "
        "needs lane sol or codex")
    assert "evaluator_failed" not in result.stdout


def test_merge_refuses_a_rename_out_of_the_guard_set(rig):
    """A21: the rename rule at the merge gate."""
    guard_pair(rig, files=[["scripts/land.sh", "scripts/merge-pr.sh"]])
    verb_refused(merge_verb(rig), "changed_files_guard_rename: scripts/merge-pr.sh -> scripts/land.sh (the old path needs guard "
        "review and no guard pattern covers the new one; land a guard pattern that covers scripts/land.sh first)")


def test_base_other_than_the_default_branch_refuses(rig):
    """A23: a pull request based on another branch is retargeted first."""
    rig.both()
    rig.set_pr(base="release")
    verb_refused(merge_verb(rig), "pr_base_not_default: baseRefName=release, the repository's default branch is main; "
        "retarget the pull request to main")


WAIVED = "Summary\nWaiver: scripts/merge-pr.sh:12 — the path is unreachable because no caller passes it\n"
RACES = {
    "head": ("pr_head_moved_before_merge: headRefOid {sha} -> {other}", {"head": OTHER}),
    "base-oid": ("pr_base_moved_before_merge: baseRefOid {c} -> {d}", {"base_oid": "d" * 40}),
    "files": ("pr_files_moved_before_merge: changedFiles 1 -> 2", {"changed": 2}),
    "files-same-count": ("pr_files_moved_before_merge: files_sha256 {notes} -> {docs_y}", None),
    "retarget-after-list": ("pr_base_moved_before_merge: baseRefName main -> release", {"base": "release"}),
    "default-changed": ("repo_default_branch_moved_before_merge: main -> trunk", {"default": "trunk"}),
    "default-and-base-changed": ("repo_default_branch_moved_before_merge: main -> trunk", {"default": "trunk", "base": "trunk"}),
    "waiver-removed": ("pr_body_moved_before_merge: body sha256 {waived} -> {plain}", {"body": "Summary\n"}),
    "draft-transition": ("pr_draft_moved_before_merge: isDraft false -> true", {"draft": True}),
    "close-transition-closed": ("pr_state_moved_before_merge: state OPEN -> CLOSED", {"state": "CLOSED"}),
    "close-transition-merged": ("pr_state_moved_before_merge: state OPEN -> MERGED", {"state": "MERGED"}),
    "body-edited": ("pr_body_moved_before_merge: body sha256 {ok} -> {ok_edited}", {"body": "ok\nedited after the check"}),
    "changed-files-count": ("pr_files_moved_before_merge: changedFiles 1 -> 2", {"changed": 2}),
    "read2-unparseable": ("pr_view_unparseable: errors", {"errors": [{"message": "rate limited"}]}),
    "read2-default-unresolved": ("repo_default_branch_unresolved: ''", {"default": ""}),
    "store-gains-open-bug": (
        "open_bug_without_waiver: {late} (a waiver line reads: Waiver: <repo-relative-path>:<line>"
        " — <reason of 20+ characters>, the separator an em dash)",
        None,
    ),
}


@pytest.mark.parametrize("race", list(RACES))
def test_pull_request_moved_between_the_check_and_the_merge_refuses(rig, race):
    """A25: the recheck binds every field read 1's decision used and runs the gate again on
    the final read and the second file list."""
    reason, state2 = RACES[race]
    if race == "waiver-removed":
        rig.set_pr(body=WAIVED)
        rig.write("claude/review-run.json", receipt("claude-empirical", SONNET))
        rig.write("sol/review-run.json", receipt("sol", SOL, bugs=1, verdict="changes_requested"))
    else:
        rig.both()
    if race == "files":
        rig.set_files(DEFAULT_FILES, second=[["notes.md", None], ["hooks/x.sh", None]])
    if race == "files-same-count":
        rig.set_files(DEFAULT_FILES, second=[["docs/y.md", None]])
    if state2 is not None:
        rig.set_state2(**state2)
    first = merge_verb(rig)
    files_sha256 = files_sha256_of(first)
    if race == "store-gains-open-bug":
        rig.write("late/review-run.json", receipt("sol", SOL, bugs=1, verdict="changes_requested"))
    expected = reason.format(
        sha=SHA, other=OTHER, c="c" * 40, d="d" * 40,
        notes=digest(["notes.md"]), docs_y=digest(["docs/y.md"]),
        waived=body_digest(WAIVED), plain=body_digest("Summary\n"),
        ok=body_digest("ok"), ok_edited=body_digest("ok\nedited after the check"),
        late=store_path(rig, "late/review-run.json"),
    )
    result = recheck_verb(rig, files_sha256)
    assert (result.returncode, result.stdout) == (2, f"{expected}\n"), (result.stdout, result.stderr)


def reader_cli(rig, *args, stdin=b"", env_update=None):
    env = receipt_rig.env(
        rig.dir,
        PATH=f"{rig.bindir}:{os.environ['PATH']}",
        MERGE_TEST_DIR=str(rig.dir),
        MERGE_TEST_REAL_GIT=shutil.which("git"),
        **(env_update or {}),
    )
    return subprocess.run(
        [sys.executable, "-I", str(rig.script.parent / "review_receipts.py"), *args],
        input=stdin, env=env, capture_output=True,
    )


def test_unrelated_update_condition_a_uses_the_existing_waiver_reader(rig):
    repo, approved, head = unrelated_history(rig)
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"), body=WAIVER_BODY)
    stale_pair(rig, approved, bugs=1, verdict="changes_requested")
    result = fallback_verbs(rig, sha=head, cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)


def test_recheck_argument_grammar(rig):
    """A27: the recheck argv is exact and its values are checked before use."""
    rig.both()
    state = json.dumps(rig.state()).encode("utf-8")
    state1 = rig.dir / "state1.json"
    state1.write_bytes(state)
    files = rig.dir / "files.jsonl"
    files.write_text('["notes.md", null]\n')
    store = str(rig.store)
    good = digest(["notes.md"])
    ok = reader_cli(rig, "recheck", SHA, store, "7", "--files", str(files), "--state1", str(state1),
                    "--files-sha256", good, "--owner", "example", "--repo", "repo", stdin=state)
    assert (ok.returncode, ok.stdout) == (0, b"ok\n"), ok.stdout + ok.stderr
    bad_hex = reader_cli(rig, "recheck", SHA, store, "7", "--files", str(files), "--state1", str(state1),
                         "--files-sha256", "xyz", "--owner", "example", "--repo", "repo", stdin=state)
    assert (bad_hex.returncode, bad_hex.stdout) == (2, b"recheck_argument_invalid: --files-sha256\n")
    bad_number = reader_cli(rig, "recheck", SHA, store, "07", "--files", str(files), "--state1", str(state1),
                            "--files-sha256", good, "--owner", "example", "--repo", "repo", stdin=state)
    assert (bad_number.returncode, bad_number.stdout) == (2, b"recheck_argument_invalid: <pr number>\n")
    missing = rig.dir / "absent.json"
    no_state1 = reader_cli(rig, "recheck", SHA, store, "7", "--files", str(files), "--state1", str(missing),
                           "--files-sha256", good, "--owner", "example", "--repo", "repo", stdin=state)
    assert (no_state1.returncode, no_state1.stdout) == (
        2, f"recheck_argument_invalid: --state1: {missing}\n".encode()
    )
    bad_owner = reader_cli(rig, "recheck", SHA, store, "7", "--files", str(files), "--state1", str(state1),
                           "--files-sha256", good, "--owner", "ex ample", "--repo", "repo", stdin=state)
    assert (bad_owner.returncode, bad_owner.stdout) == (2, b"recheck_argument_invalid: --owner/--repo\n")
    no_repository = reader_cli(rig, "recheck", SHA, store, "7", "--files", str(files), "--state1",
                               str(state1), "--files-sha256", good, stdin=state)
    assert (no_repository.returncode, no_repository.stdout) == (2, b"")
    old = reader_cli(rig, "recheck", SHA, store, "7", "--files", str(files), "--base", "main",
                     "--base-oid", "c" * 40, "--files-sha256", good, "--owner", "example", "--repo", "repo", stdin=state)
    assert (old.returncode, old.stdout) == (2, b"")
    assert old.stderr.startswith(b"usage: review_receipts.py merge")


def test_state_fields_compare_every_field_pr_state_returns(reader, tmp_path):
    """A28: the recheck compares every field pr_state returns, each with its own refusal."""
    valid = state_document()
    fields = [field for field, _ in reader.STATE_FIELDS]
    assert len(fields) == len(set(fields))
    assert set(fields) == set(reader.pr_state(json.dumps(valid).encode()).keys())
    state1 = tmp_path / "state1.json"
    state1.write_text(json.dumps(valid))
    changes = {
        "default": ({"default": "trunk", "base": "main"}, "repo_default_branch_moved_before_merge: main -> trunk"),
        "headRefOid": ({"head": OTHER}, f"pr_head_moved_before_merge: headRefOid {SHA} -> {OTHER}"),
        "baseRefName": ({"base": "release"}, "pr_base_moved_before_merge: baseRefName main -> release"),
        "baseRefOid": ({"base_oid": "d" * 40}, f"pr_base_moved_before_merge: baseRefOid {'c' * 40} -> {'d' * 40}"),
        "state": ({"state": "CLOSED"}, "pr_state_moved_before_merge: state OPEN -> CLOSED"),
        "isDraft": ({"draft": True}, "pr_draft_moved_before_merge: isDraft false -> true"),
        "body": ({"body": None}, f"pr_body_moved_before_merge: body sha256 {body_digest('ok')} -> {body_digest(None)}"),
        "changedFiles": ({"changed": 2}, "pr_files_moved_before_merge: changedFiles 1 -> 2"),
    }
    assert set(changes) == set(fields)
    for field, (change, text) in changes.items():
        moved = json.dumps(state_document(**change)).encode()
        with pytest.raises(reader.Refusal) as refused_field:
            reader.recheck_check(moved, SHA, str(tmp_path / "no-store"), 7, str(tmp_path / "no-files"),
                                 str(state1), "0" * 64, "example/repo")
        assert str(refused_field.value) == text, field


# The base check: the base branch's current tip must be in the pinned head, so
# any CI run on the head, a rerun included, tested the tree that merges.
TIP = "d" * 40
BASE_ENDPOINT = f"repos/example/repo/compare/main...{SHA}"
UPDATE_HINT = (
    "update the branch, wait for CI, then run scripts/merge-pr.sh; "
    "re-review only if a PR file changed or merge-pr.sh's fallback refused"
)


def serve_base(rig, doc=None, raw=None):
    """What the base comparison returns: `doc` as JSON, or `raw` bytes as they are."""
    (rig.dir / "base-compare.json").write_bytes(raw if raw is not None else json.dumps(doc).encode())


def comparison(status, ahead, behind, tip=TIP):
    """A compare response, trimmed to the fields GitHub always sends that the check reads."""
    return {"status": status, "ahead_by": ahead, "behind_by": behind, "total_commits": ahead,
            "base_commit": {"sha": tip}, "merge_base_commit": {"sha": "f" * 40},
            "commits": [], "files": []}


@pytest.mark.parametrize("status,ahead", [("ahead", 3), ("identical", 0)])
def test_base_tip_in_the_head_merges(rig, status, ahead):
    """B1: behind_by 0 passes, after exactly one base read."""
    serve_base(rig, comparison(status, ahead, 0))
    verb_ok(base_check(rig))
    assert base_reads(rig) == [["api", BASE_ENDPOINT]]


@pytest.mark.parametrize("status,ahead,behind", [("diverged", 3, 2), ("behind", 0, 1)])
def test_head_behind_the_base_tip_refuses(rig, status, ahead, behind):
    """B2: behind_by > 0 refuses base_not_in_head, with the update hint.
    This is the rerun case: the run's green says nothing about the base it never saw."""
    serve_base(rig, comparison(status, ahead, behind))
    result = base_check(rig)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout == (
        f"base_not_in_head: the head {SHA} is {behind} commit(s) behind main at "
        f"{TIP} (status {status}); {UPDATE_HINT}\n"
    ), result.stdout


def test_failed_base_read_refuses_by_name(rig):
    """B3: a failed compare call refuses by name, even when it printed a passing body."""
    result = base_check(rig, extra_env={"GH_BASE_STATUS": "1"})
    verb_refused(result, f"base_compare_failed: gh api {BASE_ENDPOINT} exited 1: gh: Not Found (HTTP 404)")
    assert rig.events()[-1] == "base"


def _without(key):
    doc = comparison("ahead", 1, 0)
    doc.pop(key)
    return json.dumps(doc).encode()


def _with(**fields):
    doc = comparison("ahead", 1, 0)
    doc.update(fields)
    return json.dumps(doc).encode()


MALFORMED = {
    "not-json": (b"<html>rate limited</html>", "the response is not JSON"),
    "empty": (b"", "the response is not JSON"),
    "a-list": (b"[]", "the response is not an object"),
    "no-behind_by": (_without("behind_by"), "behind_by is null, not a count"),
    "behind_by-string": (_with(behind_by="0"), 'behind_by is "0", not a count'),
    "behind_by-bool": (_with(behind_by=False), "behind_by is false, not a count"),
    "behind_by-negative": (_with(behind_by=-1), "behind_by is -1, not a count"),
    "no-ahead_by": (_without("ahead_by"), "ahead_by is null, not a count"),
    "no-status": (_without("status"), "status is null"),
    "status-unknown": (_with(status="unknown"), 'status is "unknown"'),
    "ahead-yet-behind": (_with(behind_by=2), "status ahead with behind_by 2"),
    "diverged-yet-not-behind": (_with(status="diverged"), "status diverged with behind_by 0"),
    "no-base_commit": (_without("base_commit"), "base_commit.sha is missing"),
    "base_commit-sha-short": (_with(base_commit={"sha": "d" * 7}), "base_commit.sha is missing"),
}


@pytest.mark.parametrize("case", list(MALFORMED))
def test_malformed_base_read_refuses(rig, case):
    """B4: a response missing a field, of the wrong type, or self-contradictory refuses by name."""
    raw, why = MALFORMED[case]
    serve_base(rig, raw=raw)
    result = base_check(rig)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout == f"base_compare_unparseable: {why}\n", result.stdout


def test_base_read_names_the_base_branch_and_the_pinned_sha(rig):
    """B5: the gate names the base branch, and the comparison is of that name and the pinned head,
    never the pull request's baseRefOid, which GitHub does not advance when the base branch moves."""
    rig.both()
    rig.set_pr(default="trunk", base="trunk", base_oid="e" * 40)
    result = merge_verb(rig)
    assert result.stdout.startswith(f"ok base=trunk base_oid={'e' * 40} "), result.stdout
    verb_ok(base_check(rig, base="trunk"))
    assert base_reads(rig) == [["api", f"repos/example/repo/compare/trunk...{SHA}"]]


def base_cli(*args, path=None):
    env = dict(os.environ)
    if path is not None:
        env["PATH"] = path
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT.parent / "base_in_head.py"), *args],
        capture_output=True, text=True, env=env,
    )


@pytest.mark.parametrize(
    "args,named",
    [
        (["example", "repo", "A" * 40, "main"], "<full sha>"),
        (["example", "repo", SHA[:39], "main"], "<full sha>"),
        (["exa/mple", "repo", SHA, "main"], "<owner>/<name>"),
        (["example", "repo", SHA, "ma in"], "<base branch name>"),
        (["example", "repo", SHA, "a..b"], "<base branch name>"),
        (["example", "repo", SHA, ""], "<base branch name>"),
    ],
)
def test_base_check_argument_grammar(rig, args, named):
    """B6: the base check validates its argv before it calls gh."""
    result = base_cli(*args, path=f"{rig.bindir}:{os.environ['PATH']}")
    assert (result.returncode, result.stdout) == (2, f"base_in_head_argument_invalid: {named}\n")
    assert rig.calls() == []


def test_base_check_without_gh_refuses_by_name(tmp_path):
    """B7: a gh that cannot start refuses by name, never passes."""
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    result = base_cli("example", "repo", SHA, "main", path=str(empty))
    assert result.returncode == 2, result.stderr
    assert result.stdout.startswith(f"base_compare_failed: gh api {BASE_ENDPOINT} could not start: "), result.stdout


# The review severity rubric at the merge gate (RV2): receipts with
# `severity_rubric` v2 carry their BUGs' cells; a block finding needs a waiver
# line and every distinct harden finding its own Hardening line.

CELL_TAGS = {"block": ("lane", "gate"), "harden": ("owner", "data"), "nit": ("lane", "docs")}
GPT = ("sol", "gpt-5.6-sol")
CLAUDE = ("claude-empirical", "claude-sonnet-5-6")


def finding(file, line, cell, reach=None, breaks=None, evidence="probed", description=None):
    """One receipt `findings` entry, f(path, line, cell, r, b, e) in the design's matrix."""
    default_reach, default_breaks = CELL_TAGS[cell]
    return {
        "file": file,
        "line": line,
        "description": description or f"finding at {file}:{line}",
        "reach": reach or default_reach,
        "reach_reason": "why it suffices",
        "breaks": breaks or default_breaks,
        "evidence": evidence,
        "cell": cell,
        "cell_reason": None,
        "if_minor": False,
    }


def rubric(family, findings=(), carried=(), head=SHA, verdict=None, **fields):
    """A v2 receipt: open_bugs is its block count and its cells match its findings."""
    cells = {name: sum(1 for entry in findings if entry["cell"] == name) for name in ("block", "harden", "nit")}
    if verdict is None:
        verdict = "changes_requested" if cells["block"] or cells["harden"] else "approved"
    doc = receipt(*family, head=head, bugs=cells["block"], verdict=verdict)
    doc.update({
        "severity_rubric": "v2",
        "findings": list(findings),
        "cells": cells,
        "hardened_carried": list(carried),
    })
    for key, value in fields.items():
        if value is DROP:
            doc.pop(key, None)
        else:
            doc[key] = value
    return doc


def hl(path, line, ticket="EOR64"):
    return f"Hardening: {path}:{line} — {ticket}"


def gate(rig, gpt_doc, claude_doc=None, body="ok"):
    rig.set_pr(body=body)
    rig.write("sol/review-run.json", gpt_doc)
    rig.write("claude/review-run.json", claude_doc if claude_doc is not None else rubric(CLAUDE))
    return merge_verb(rig)


HARDENING_SHAPE = "Hardening: <repo-relative-path>:<line> — <ticket>"


# B. The cell function.

TABLE = {
    ("lane", "gate"): "block", ("lane", "data"): "block", ("lane", "avail"): "harden",
    ("lane", "docs"): "nit", ("lane", "evidence"): "harden",
    ("owner", "gate"): "block", ("owner", "data"): "harden", ("owner", "avail"): "harden",
    ("owner", "docs"): "nit", ("owner", "evidence"): "harden",
}
for _reach in ("concurrent", "user"):
    for _breaks in ("gate", "data", "avail", "docs", "evidence"):
        TABLE[(_reach, _breaks)] = TABLE[("lane", _breaks)]


@pytest.mark.parametrize(("reach", "breaks"), sorted(TABLE), ids=[f"{r}-{b}" for r, b in sorted(TABLE)])
def test_cell_table(reader, reach, breaks):
    """B1-B6, B13: each table cell, probed, located, off the guard set."""
    assert reader.cell(reach, breaks, "probed", True, False) == (TABLE[(reach, breaks)], None)


def test_owner_gate_is_block(reader):
    """B3: the ratified v2 cell."""
    assert reader.cell("owner", "gate", "probed", True, False) == ("block", None)


@pytest.mark.parametrize(("reach", "breaks"), [("lane", "gate"), ("user", "data"), ("owner", "gate")])
def test_read_evidence_turns_block_into_harden(reader, reach, breaks):
    """B7."""
    assert reader.cell(reach, breaks, "read", True, False) == ("harden", "unprobed")


def test_read_evidence_leaves_harden_and_nit_alone(reader):
    """B8: a reason only when a block was lowered."""
    assert reader.cell("owner", "data", "read", True, False) == ("harden", None)
    assert reader.cell("lane", "avail", "read", True, False) == ("harden", None)
    assert reader.cell("lane", "docs", "read", True, False) == ("nit", None)


@pytest.mark.parametrize(
    ("reach", "breaks", "evidence"),
    [("owner", "data", "probed"), ("lane", "avail", "probed"), ("lane", "gate", "read")],
)
def test_unlocated_harden_turns_into_block(reader, reach, breaks, evidence):
    """B9: the unprobed harden is raised again (the adjustments' order)."""
    assert reader.cell(reach, breaks, evidence, False, False) == ("block", "unlocated")


def test_unlocated_block_and_nit_are_unchanged(reader):
    """B10."""
    assert reader.cell("lane", "gate", "probed", False, False) == ("block", None)
    assert reader.cell("lane", "docs", "probed", False, False) == ("nit", None)


@pytest.mark.parametrize(
    ("words", "named"),
    [
        (("root", "gate", "probed"), "reach='root'"),
        (("lane", "crash", "probed"), "breaks='crash'"),
        (("lane", "gate", "guessed"), "evidence='guessed'"),
    ],
)
def test_cell_refuses_unknown_words(reader, words, named):
    """B11: the reader is the one vocabulary home."""
    with pytest.raises(reader.Refusal) as refused:
        reader.cell(*words, True, False)
    assert str(refused.value) == f"cell_word_unknown: {named}"


def test_cell_is_exhaustive(reader):
    """B12: every word, located and guard combination has a cell and a known reason."""
    import itertools

    product = itertools.product(
        ("lane", "concurrent", "user", "owner"),
        ("gate", "data", "avail", "docs", "evidence"),
        ("probed", "quoted", "read"),
        (True, False),
        (True, False),
    )
    seen = 0
    for words in product:
        cell, reason = reader.cell(*words)
        assert cell in {"block", "harden", "nit"}, words
        assert reason in {None, "guard-file", "unprobed", "unlocated"}, words
        seen += 1
    assert seen == 4 * 5 * 3 * 2 * 2


@pytest.mark.parametrize("reach", ["lane", "concurrent", "user", "owner"])
def test_evidence_break_is_harden_off_guard_files(reader, reach):
    """B13."""
    assert reader.cell(reach, "evidence", "probed", True, False) == ("harden", None)


def test_evidence_break_blocks_on_guard_files(reader):
    """B14: the missing test on a guard file is the merge gate's own evidence."""
    assert reader.cell("lane", "evidence", "probed", True, True) == ("block", "guard-file")
    assert reader.cell("owner", "evidence", "probed", True, True) == ("block", "guard-file")


def test_guard_flag_changes_nothing_else(reader):
    """B15."""
    assert reader.cell("lane", "gate", "probed", True, True) == ("block", None)
    assert reader.cell("owner", "data", "probed", True, True) == ("harden", None)
    assert reader.cell("lane", "docs", "probed", True, True) == ("nit", None)


def test_unlocated_evidence_break_blocks(reader):
    """B16."""
    assert reader.cell("lane", "evidence", "probed", False, False) == ("block", "unlocated")


def test_quoted_evidence_blocks_like_probed(reader):
    """B17."""
    assert reader.cell("lane", "gate", "quoted", True, False) == ("block", None)
    assert reader.cell("owner", "gate", "quoted", True, False) == ("block", None)


# E11. An if-minor round's receipt is held to both families on its head.


def test_if_minor_round_still_needs_both_families_at_merge(rig):
    rig.write("claude/review-run.json", rubric(CLAUDE, uncounted_reason="if-minor-fix", counts_toward_cap=False))
    rig.write("sol/review-run.json", rubric(GPT, head=OTHER))
    verb_refused(merge_verb(rig), "receipt_one_family_only")


# F. The merge gate.


def test_harden_only_receipts_with_lines_merge(rig):
    """F1."""
    result = gate(rig, rubric(GPT, [finding("scripts/review", 93, "harden")]), body=hl("scripts/review", 93))
    assert result.returncode == 0, result.stdout


def test_harden_without_a_line_refuses_by_name(rig):
    """F2."""
    result = gate(rig, rubric(GPT, [finding("scripts/review", 93, "harden")]))
    verb_refused(result, "harden_without_hardening_line")
    assert "sol/review-run.json scripts/review:93" in result.stdout
    assert HARDENING_SHAPE in result.stdout


def test_each_harden_finding_needs_its_own_line(rig):
    """F3."""
    doc = rubric(GPT, [finding("a.sh", 1, "harden"), finding("b.sh", 2, "harden")])
    result = gate(rig, doc, body=hl("a.sh", 1))
    verb_refused(result, "harden_without_hardening_line")
    assert " b.sh:2 — " in result.stdout


@pytest.mark.parametrize("lines", [1, 2])
def test_two_findings_at_one_locator_need_two_lines(rig, lines):
    """F3b: lines are consumed, one per distinct finding."""
    doc = rubric(GPT, [
        finding("a.sh", 1, "harden", description="desc one"),
        finding("a.sh", 1, "harden", description="desc two"),
    ])
    result = gate(rig, doc, body="\n".join([hl("a.sh", 1)] * lines))
    if lines == 1:
        verb_refused(result, "harden_without_hardening_line")
        assert "a.sh:1 — desc two" in result.stdout
    else:
        assert result.returncode == 0, result.stdout


HARDENING_TAIL = (
    "(a hardening line reads: Hardening: <repo-relative-path>:<line> — <ticket>[ (alias <ALIAS>)]; "
    "a carried finding needs none once a settle command of its lane names it fixed; a blind round confirms no fix)"
)


def test_every_missing_hardening_line_is_named_in_one_refusal(rig):
    """F3c: three findings across two receipts, one refusal, in (path, line, receipt) order."""
    sol, claude = store_path(rig, "sol/review-run.json"), store_path(rig, "claude/review-run.json")
    result = gate(
        rig,
        rubric(GPT, [finding("b.sh", 2, "harden", description="sol b2"), finding("a.sh", 9, "harden", description="sol a9")]),
        rubric(CLAUDE, [finding("a.sh", 3, "harden", description="claude a3")]),
    )
    verb_refused(result, "harden_without_hardening_line")
    assert result.stdout == (
        "harden_without_hardening_line: 3 harden findings have no Hardening line; "
        f"add all 3 in one body edit {HARDENING_TAIL}:\n"
        f"  {claude} a.sh:3 — claude a3 [raised claude-empirical r1]\n"
        f"  {sol} a.sh:9 — sol a9 [raised sol r1]\n"
        f"  {sol} b.sh:2 — sol b2 [raised sol r1]\n"
    )


def test_one_missing_hardening_line_reads_as_before(rig):
    """F3d: with exactly one line missing, the refusal is byte-identical to the single-finding text."""
    sol = store_path(rig, "sol/review-run.json")
    doc = rubric(GPT, [finding("a.sh", 1, "harden", description="one"), finding("b.sh", 2, "harden", description="two")])
    result = gate(rig, doc, body=hl("a.sh", 1))
    verb_refused(result, "harden_without_hardening_line")
    assert result.stdout == (
        f"harden_without_hardening_line: {sol} b.sh:2 — two [raised sol r1] "
        f"{HARDENING_TAIL}\n"
    )


def test_every_hardening_line_present_merges(rig):
    """F3e: the three findings of F3c, every line written, merge."""
    result = gate(
        rig,
        rubric(GPT, [finding("b.sh", 2, "harden", description="sol b2"), finding("a.sh", 9, "harden", description="sol a9")]),
        rubric(CLAUDE, [finding("a.sh", 3, "harden", description="claude a3")]),
        body="\n".join([hl("a.sh", 3), hl("a.sh", 9), hl("b.sh", 2)]),
    )
    verb_ok(result)


def test_one_finding_in_two_receipts_is_one_entry(rig):
    """F3f: the same finding at one path:line in both receipts is listed once."""
    sol, claude = store_path(rig, "sol/review-run.json"), store_path(rig, "claude/review-run.json")
    same = finding("a.sh", 1, "harden", description="same text")
    result = gate(rig, rubric(GPT, [same, finding("b.sh", 2, "harden", description="other")]), rubric(CLAUDE, [same]))
    verb_refused(result, "harden_without_hardening_line")
    assert "2 harden findings have no Hardening line" in result.stdout
    assert result.stdout.count(" a.sh:1 — same text") == 1
    assert (
        f"  {claude} a.sh:1 — same text [raised claude-empirical r1]\n" in result.stdout
        or f"  {sol} a.sh:1 — same text [raised sol r1]\n" in result.stdout
    )


@pytest.mark.parametrize("line", [hl("scripts/review", 94), hl("scripts/reviews", 93)])
def test_line_must_match_path_and_line_exactly(rig, line):
    """F4."""
    result = gate(rig, rubric(GPT, [finding("scripts/review", 93, "harden")]), body=line)
    verb_refused(result, "harden_without_hardening_line")


def test_block_with_a_hardening_line_still_refuses(rig):
    """F5: a Hardening line never lifts a block."""
    result = gate(rig, rubric(GPT, [finding("scripts/review", 93, "block")]), body=hl("scripts/review", 93))
    verb_refused(result, "open_bug_without_waiver")


def test_waiver_does_not_lift_a_missing_hardening_line(rig):
    """F6."""
    doc = rubric(GPT, [finding("a.sh", 1, "block"), finding("b.sh", 2, "harden")])
    result = gate(rig, doc, body=WAIVER_BODY)
    verb_refused(result, "harden_without_hardening_line")
    assert " b.sh:2 — " in result.stdout


def test_block_and_harden_need_both_lines(rig):
    """F7."""
    doc = rubric(GPT, [finding("a.sh", 1, "block"), finding("b.sh", 2, "harden")])
    result = gate(rig, doc, body=WAIVER_BODY + hl("b.sh", 2) + "\n")
    assert result.returncode == 0, result.stdout


def test_carried_harden_findings_need_lines_too(rig):
    """F8: a finding hardened in an earlier round still needs its line."""
    result = gate(rig, rubric(GPT, carried=[finding("a.sh", 1, "harden")]))
    verb_refused(result, "harden_without_hardening_line")
    assert " a.sh:1 — " in result.stdout


def residual_gate(rig, residual, body):
    """Round 1 (on another head) has a block finding; round 2 reports its residual again."""
    rig.write("sol-r1/review-run.json", rubric(GPT, [finding("a.sh", 1, "block")], head=OTHER, round=1))
    return gate(rig, rubric(GPT, [residual], round=2), body=body)


@pytest.mark.parametrize("line", [False, True])
def test_harden_residual_of_a_block_finding_needs_its_own_line(rig, line):
    """F-B1a: a residual re-tagged harden in round 2 is that receipt's harden finding."""
    residual = finding("a.sh", 1, "harden", description="the residual of a.sh:1")
    result = residual_gate(rig, residual, body=hl("a.sh", 1) if line else "ok")
    if line:
        assert result.returncode == 0, result.stdout
    else:
        verb_refused(result, "harden_without_hardening_line")
        assert "sol/review-run.json a.sh:1 — the residual of a.sh:1" in result.stdout


def test_block_residual_of_a_block_finding_stays_block(rig):
    """F-B1b: a residual re-tagged block in round 2 is an open BUG; a Hardening line does not lift it."""
    residual = finding("a.sh", 1, "block", description="the residual of a.sh:1")
    result = residual_gate(rig, residual, body=hl("a.sh", 1))
    verb_refused(result, "open_bug_without_waiver: ")
    assert "sol/review-run.json" in result.stdout


def test_identical_finding_in_both_receipts_is_one_finding(rig):
    """F9."""
    same = finding("a.sh", 1, "harden", description="same text")
    result = gate(rig, rubric(GPT, [same]), rubric(CLAUDE, [same]), body=hl("a.sh", 1))
    assert result.returncode == 0, result.stdout


def test_different_descriptions_across_families_are_two_findings(rig):
    """F9b."""
    result = gate(
        rig,
        rubric(GPT, [finding("a.sh", 1, "harden", description="text one")]),
        rubric(CLAUDE, [finding("a.sh", 1, "harden", description="text two")]),
        body=hl("a.sh", 1),
    )
    verb_refused(result, "harden_without_hardening_line")


def test_owner_gate_blocks_at_merge(rig, reader):
    """F10: the writer's cell for owner x gate, carried to the gate."""
    cell, reason = reader.cell("owner", "gate", "probed", True, False)
    entry = dict(finding("a.sh", 1, cell, "owner", "gate"), cell_reason=reason)
    result = gate(rig, rubric(GPT, [entry]), body=hl("a.sh", 1))
    verb_refused(result, "open_bug_without_waiver")


@pytest.mark.parametrize(
    "line",
    [
        "Hardening: a.sh:3 — tbd",
        "Hardening: a.sh:3 — EOR",
        "Hardening: a.sh:3 — 64",
        "Hardening: /a.sh:3 — EOR64",
        "Hardening: ../a.sh:3 — EOR64",
        "Hardening: a.sh:0 — EOR64",
        "Hardening: a.sh:3 - EOR64",
        "Hardening: a.sh:3 — EOR64 because",
        "Hardening: a.sh 3 — EOR64",
        "Hardening:a.sh:3 — EOR64",
    ],
)
def test_malformed_hardening_line_is_no_line(rig, line):
    """F11."""
    result = gate(rig, rubric(GPT, [finding("a.sh", 3, "harden")]), body=f"Summary\n{line}\n")
    verb_refused(result, "harden_without_hardening_line")
    assert HARDENING_SHAPE in result.stdout


@pytest.mark.parametrize(
    "line",
    [
        "Hardening: a.sh:3 — EOR64",
        "Hardening: a.sh:3 — RV3",
        "Hardening: a.sh:3 — #1101",
        "Hardening: a.sh:3 — smithadifd/claude-toolkit#1101",
        "hardening: a.sh:3 — EOR64",
        "  Hardening: a.sh:3 — EOR64  ",
    ],
)
def test_well_formed_hardening_lines_pass(rig, line):
    """F12."""
    result = gate(rig, rubric(GPT, [finding("a.sh", 3, "harden")]), body=f"Summary\n{line}\n")
    assert result.returncode == 0, result.stdout


# The optional alias annotation: `<ticket> (alias <ALIAS>)`. A roadmap ticket
# headed under two ids (`SWEEP-STALE-REFS-H1 (alias SWEEP-FILE-SCP)`) can be
# copied as its heading reads; the ticket stays the id the gate records.
ALIAS_LINES = [
    "Hardening: a.sh:3 — SWEEP-STALE-REFS-H1 (alias SWEEP-FILE-SCP)",
    "Hardening: a.sh:3 — EOR64 (alias X)",
    "Hardening: a.sh:3 — #1101 (alias SWEEP-FILE-SCP)",
    "Hardening: a.sh:3 — smithadifd/claude-toolkit#1101 (alias SWEEP-FILE-SCP)",
    "hardening: a.sh:3 — EOR64 (ALIAS sweep-file-scp)",
    "  Hardening: a.sh:3 — EOR64 (alias SWEEP-FILE-SCP)  ",
]

ALIAS_NEAR_MISSES = [
    "Hardening: a.sh:3 — EOR64 (alias)",
    "Hardening: a.sh:3 — EOR64 (alias )",
    "Hardening: a.sh:3 — EOR64 (aka SWEEP-FILE-SCP)",
    "Hardening: a.sh:3 — EOR64 (alias SWEEP FILE-SCP)",
    "Hardening: a.sh:3 — EOR64 (alias SWEEP-FILE-SCP",
    "Hardening: a.sh:3 — EOR64 (alias SWEEP-FILE-SCP) trailing",
    "Hardening: a.sh:3 — EOR64 (alias SWEEP-FILE-SCP) (alias OTHER-ID)",
    "Hardening: a.sh:3 — (alias SWEEP-FILE-SCP) EOR64",
    "Hardening: a.sh:3 — EOR64  (alias SWEEP-FILE-SCP)",
    "Hardening: a.sh:3 — EOR64(alias SWEEP-FILE-SCP)",
    "Hardening: a.sh:3 — EOR64 (alias  SWEEP-FILE-SCP)",
    "Hardening: a.sh:3 — EOR64 (alias SWEEP-FILE-SCP )",
    "Hardening: a.sh:3 — EOR64 (alias 9-LIVES)",
    "Hardening: a.sh:3 — EOR64 (alias #7)",
    "Hardening: a.sh:3 — tbd (alias SWEEP-FILE-SCP)",
]


@pytest.mark.parametrize("line", ALIAS_LINES)
def test_hardening_line_with_an_alias_passes(rig, line):
    result = gate(rig, rubric(GPT, [finding("a.sh", 3, "harden")]), body=f"Summary\n{line}\n")
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("line", ALIAS_NEAR_MISSES)
def test_malformed_alias_annotation_is_no_line(rig, reader, line):
    assert reader.HARDENING.match(line) is None
    result = gate(rig, rubric(GPT, [finding("a.sh", 3, "harden")]), body=f"Summary\n{line}\n")
    verb_refused(result, "harden_without_hardening_line")
    assert HARDENING_SHAPE + "[ (alias <ALIAS>)]" in result.stdout


def test_the_alias_never_replaces_the_ticket(reader):
    """Group 3, the ticket every reader records, is the id before the annotation."""
    match = reader.HARDENING.match("Hardening: a.sh:3 — SWEEP-STALE-REFS-H1 (alias SWEEP-FILE-SCP)")
    assert match.group(3) == "SWEEP-STALE-REFS-H1"
    assert reader.hardening_lines("Hardening: a.sh:3 — #12 (alias SWEEP-FILE-SCP)") == [("a.sh", 3)]


@pytest.mark.parametrize("ticket", ["#7", "example/repo#7", "EXAMPLE/REPO#7"])
def test_hardening_line_naming_the_pull_request_behind_an_alias_refuses(rig, ticket):
    """The ticket, not the alias, is compared with the pull request being merged."""
    body = hl("a.sh", 3, f"{ticket} (alias SWEEP-FILE-SCP)")
    result = gate(rig, rubric(GPT, [finding("a.sh", 3, "harden")]), body=f"Summary\n{body}\n")
    verb_refused(result, f"harden_self_referential_ticket: {body} (the ticket is this pull request")


@pytest.mark.parametrize("path", ["./a.sh", "a//b.sh", "a/../b.sh"])
def test_hardening_line_path_rules_match_the_waivers(rig, path):
    """F13: paths are never normalized, so these never name a finding."""
    result = gate(rig, rubric(GPT, [finding(path, 3, "harden")]), body=hl(path, 3))
    verb_refused(result, "harden_without_hardening_line")


def test_recheck_runs_the_hardening_gate_too(rig):
    """F14: a harden receipt filed between the check and the recheck refuses at the recheck."""
    rig.set_pr(body=hl("a.sh", 1))
    rig.write("sol/review-run.json", rubric(GPT, [finding("a.sh", 1, "harden")]))
    rig.write("claude/review-run.json", rubric(CLAUDE))
    files_sha256 = files_sha256_of(merge_verb(rig))
    rig.write("late/review-run.json", rubric(GPT, [finding("b.sh", 2, "harden")]))
    result = recheck_verb(rig, files_sha256)
    verb_refused(result, "harden_without_hardening_line")
    assert f"{store_path(rig, 'late/review-run.json')} b.sh:2 — " in result.stdout


def test_legacy_and_rubric_receipts_mix(rig):
    """F15."""
    result = gate(
        rig, rubric(GPT, [finding("a.sh", 1, "harden")]),
        receipt("claude-empirical", "claude-sonnet-5-6"), body=hl("a.sh", 1),
    )
    assert result.returncode == 0, result.stdout


def test_legacy_open_bug_still_needs_a_waiver(rig):
    """F16."""
    result = gate(
        rig, receipt("sol", "gpt-5.6-sol", bugs=1, verdict="changes_requested"),
        rubric(CLAUDE), body=hl("a.sh", 1),
    )
    verb_refused(result, "open_bug_without_waiver")


def unreadable(file, line, reason):
    """A BUG whose tags the runner could not read, in the runner's receipt shape."""
    return dict(
        finding(file, line, "block"),
        reach=None, reach_reason=None, breaks=None, evidence=None, cell_reason=reason,
    )


@pytest.mark.parametrize("reason", ["untagged", "tag_invalid"])
def test_unreadable_bug_is_an_open_bug_named_in_the_refusal(rig, reason):
    """F20: an untagged or mis-tagged BUG blocks like any open BUG, and is named."""
    result = gate(rig, rubric(GPT, [unreadable("scripts/review", 93, reason)]))
    verb_refused(result, "open_bug_without_waiver")
    assert (
        f"sol/review-run.json scripts/review:93 cell_reason={reason} (a waiver line reads"
        in result.stdout
    ), result.stdout


def test_unlocated_unreadable_bug_prints_dashes(rig):
    """F20b."""
    result = gate(rig, rubric(GPT, [unreadable(None, None, "untagged")]))
    verb_refused(result, "open_bug_without_waiver")
    assert "sol/review-run.json -:- (unlocated: waiver only) cell_reason=untagged (" in result.stdout


def test_unreadable_bug_takes_the_waiver_path(rig):
    """F21: the existing waiver path still applies."""
    result = gate(rig, rubric(GPT, [unreadable("scripts/review", 93, "untagged")]), body=WAIVER_BODY)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("cell", ["harden", "nit"])
def test_unreadable_bug_outside_the_block_cell_is_unparseable(rig, cell):
    """F22: an unreadable BUG is only ever a block."""
    entry = dict(unreadable("a.sh", 1, "untagged"), cell=cell)
    result = gate(rig, rubric(GPT, [entry]))
    verb_refused(result, "receipt_findings_unparseable")
    assert f"cell={cell!r} with cell_reason='untagged'" in result.stdout


def test_null_tag_word_on_a_tagged_finding_stays_unparseable(rig):
    """F23: null tag words are accepted only beside an unreadable cell_reason."""
    entry = dict(finding("a.sh", 1, "block"), reach=None)
    result = gate(rig, rubric(GPT, [entry]))
    verb_refused(result, "receipt_findings_unparseable")
    assert "reach=None" in result.stdout


# G. Receipt shape and back-compat.


@pytest.mark.parametrize("version", ["v3", 1, None])
def test_unknown_rubric_version_refuses(rig, version):
    """G2."""
    result = gate(rig, rubric(GPT, severity_rubric=version))
    verb_refused(result, "receipt_rubric_unknown")
    assert f"severity_rubric={version!r}" in result.stdout


@pytest.mark.parametrize("key", ["findings", "cells", "hardened_carried"])
def test_findings_without_severity_rubric_refuse(rig, key):
    """G3: a half-stamped receipt is never trusted."""
    doc = receipt("sol", "gpt-5.6-sol")
    doc[key] = rubric(GPT)[key]
    result = gate(rig, doc)
    verb_refused(result, "receipt_rubric_unknown")
    assert "(findings without severity_rubric)" in result.stdout


@pytest.mark.parametrize("value", [{}, "x"])
def test_findings_not_a_list_refuses(rig, value):
    """G4."""
    doc = rubric(GPT)
    doc["findings"] = value
    verb_refused(gate(rig, doc), "receipt_findings_unparseable")


@pytest.mark.parametrize(
    ("key", "value"),
    [("cell", "maybe"), ("reach", "root"), ("breaks", 3), ("evidence", DROP), ("file", 7), ("line", 0),
     ("description", None)],
)
def test_finding_entry_shape_refuses(rig, key, value):
    """G5: each key is checked, naming it."""
    entry = finding("a.sh", 1, "block")
    if value is DROP:
        del entry[key]
    else:
        entry[key] = value
    doc = rubric(GPT, [finding("a.sh", 1, "block")])
    doc["findings"] = [entry]
    result = gate(rig, doc, body=WAIVER_BODY)
    verb_refused(result, "receipt_findings_unparseable")
    assert f"findings[0] {key}=" in result.stdout


@pytest.mark.parametrize(
    "cells",
    [{"block": 1}, {"block": -1, "harden": 0, "nit": 0}, {"block": "1", "harden": 0, "nit": 0}, []],
)
def test_cells_shape_refuses(rig, cells):
    """G6."""
    doc = rubric(GPT, [finding("a.sh", 1, "block")], cells=cells)
    verb_refused(gate(rig, doc, body=WAIVER_BODY), "receipt_findings_unparseable")


@pytest.mark.parametrize(
    ("open_bugs", "cells", "named"),
    [
        (1, {"block": 2, "harden": 0, "nit": 0}, "(cells.block 2, 1 findings)"),
        (0, {"block": 1, "harden": 0, "nit": 0}, "(cells.block 1, open_bugs 0)"),
    ],
)
def test_block_count_must_match_open_bugs_and_entries(rig, open_bugs, cells, named):
    """G7."""
    doc = rubric(GPT, [finding("a.sh", 1, "block")], open_bugs=open_bugs, cells=cells)
    result = gate(rig, doc, body=WAIVER_BODY)
    verb_refused(result, "receipt_contradictory")
    assert named in result.stdout


@pytest.mark.parametrize(
    ("findings", "cells", "named"),
    [
        ([], {"block": 0, "harden": 1, "nit": 0}, "(cells.harden 1, 0 findings)"),
        ([finding("a.sh", 1, "harden")], {"block": 0, "harden": 0, "nit": 1}, "(cells.harden 0, 1 findings)"),
    ],
)
def test_harden_and_nit_counts_must_match_their_entries(rig, findings, cells, named):
    """G11: a harden count with no entry would otherwise merge with no line."""
    doc = rubric(GPT, findings, verdict="changes_requested", cells=cells)
    result = gate(rig, doc)
    verb_refused(result, "receipt_contradictory")
    assert named in result.stdout


@pytest.mark.parametrize("carried", ["none", [{}]])
def test_hardened_carried_shape_refuses(rig, carried):
    """G8."""
    verb_refused(gate(rig, rubric(GPT, hardened_carried=carried)), "receipt_findings_unparseable")


def test_stale_rubric_receipt_shape_is_not_read(rig):
    """G9: a stale receipt's body is never read."""
    stale = rubric(GPT, head=OTHER)
    stale["findings"] = "x"
    rig.write("stale/review-run.json", stale)
    result = gate(rig, rubric(GPT))
    assert result.returncode == 0, result.stdout


def test_rubric_receipt_contradictory_rules(rig):
    """G10: a change request needs at least one finding; a harden-only one passes
    the contradiction test and then needs its line."""
    empty = rubric(GPT, verdict="changes_requested")
    result = gate(rig, empty)
    verb_refused(result, "receipt_contradictory")
    assert "(changes_requested with no block, harden or nit finding)" in result.stdout


NIT_OUTSIDE = finding("docs/elsewhere.md", 3, "nit")


@pytest.mark.parametrize("nits", [1, 2])
def test_nit_only_change_request_merges(rig, nits):
    """A change request whose every finding is a nit has open_bugs 0 and needs
    no line: the direct gate passes it like an approval."""
    findings = [finding("docs/elsewhere.md", line, "nit") for line in range(1, nits + 1)]
    doc = rubric(GPT, findings, verdict="changes_requested")
    assert (doc["open_bugs"], doc["cells"]) == (0, {"block": 0, "harden": 0, "nit": nits})
    result = gate(rig, doc)
    assert result.returncode == 0, result.stdout


def test_nit_beside_a_block_finding_is_an_open_bug(rig):
    """A nit never lowers the block count: the block is an open BUG."""
    doc = rubric(GPT, [NIT_OUTSIDE, finding("a.sh", 1, "block")], verdict="changes_requested")
    assert doc["open_bugs"] == 1
    verb_refused(gate(rig, doc), "open_bug_without_waiver")


def test_nit_beside_a_harden_finding_needs_its_hardening_line(rig):
    """A harden finding is not an open BUG (open_bugs is the block count), but it
    still needs its own Hardening line; the nit beside it changes nothing."""
    doc = rubric(GPT, [NIT_OUTSIDE, finding("a.sh", 1, "harden")], verdict="changes_requested")
    assert doc["open_bugs"] == 0
    verb_refused(gate(rig, doc), "harden_without_hardening_line")
    assert gate(rig, doc, body=hl("a.sh", 1)).returncode == 0


@pytest.mark.parametrize(
    ("findings", "cells", "open_bugs", "reason", "named"),
    [
        pytest.param(
            [finding("a.sh", 1, "block")], {"block": 0, "harden": 0, "nit": 1}, 0,
            "receipt_contradictory", "(cells.block 0, 1 findings)", id="block-entry-counted-as-nit",
        ),
        pytest.param(
            [NIT_OUTSIDE], {"block": 0, "harden": 0, "nit": 2}, 0,
            "receipt_contradictory", "(cells.nit 2, 1 findings)", id="nit-count-disagrees",
        ),
        pytest.param(
            [dict(NIT_OUTSIDE, cell="minor")], {"block": 0, "harden": 0, "nit": 1}, 0,
            "receipt_findings_unparseable", "findings[0] cell='minor'", id="unknown-cell",
        ),
        pytest.param(
            [{key: value for key, value in NIT_OUTSIDE.items() if key != "cell"}],
            {"block": 0, "harden": 0, "nit": 1}, 0,
            "receipt_findings_unparseable", "findings[0] cell=None", id="missing-cell",
        ),
        pytest.param(
            [NIT_OUTSIDE], {"block": 0, "harden": 0, "nit": 1}, None,
            "receipt_open_bugs_unknown", "", id="unknown-count-is-not-re-derived",
        ),
    ],
)
def test_nit_only_change_request_fails_closed_unless_proven(
    rig, findings, cells, open_bugs, reason, named
):
    """The all-nit reading needs findings and cells that agree; a receipt whose
    count is unknown stays unknown (the reader never re-derives it)."""
    doc = rubric(GPT, verdict="changes_requested", cells=cells, open_bugs=open_bugs)
    doc["findings"] = findings
    result = gate(rig, doc)
    verb_refused(result, reason)
    assert named in result.stdout


def test_harden_only_change_request_passes_the_contradiction_check(rig):
    """G10: the harden-only receipt reaches the Hardening check."""
    result = gate(rig, rubric(GPT, [finding("a.sh", 1, "harden")], verdict="changes_requested"))
    verb_refused(result, "harden_without_hardening_line")


# A lane that ran but gave no countable verdict leaves an `unparseable` or a
# `crashed` receipt. Neither counts, by name, whatever the body says; a seat's
# adjudication of an unparseable one counts as that lane's receipt.


def failed(lane, model, verdict, head=SHA):
    """A failed run's receipt, as `scripts/review run` writes it."""
    doc = receipt(lane, model, head=head, bugs=None, verdict=verdict)
    doc["failure"] = {
        "reason": "review_run_lane_failed: exit=1" if verdict == "crashed"
        else "review_run_verdict_unparseable: adapter=claude-fresh cause=x",
        "exit_code": 1 if verdict == "crashed" else 0,
        "log_path": "/dev/null",
        "raw_output_path": "/dev/null",
    }
    return doc


@pytest.mark.parametrize("verdict", ["unparseable", "crashed"])
@pytest.mark.parametrize("body", ["ok", WAIVER_BODY], ids=["no-waiver", "waiver"])
def test_a_failed_receipt_refuses_by_name_even_with_a_waiver(rig, verdict, body):
    rig.set_pr(body=body)
    rig.write("pr-7-claude-empirical-r1/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    rig.write("pr-7-sol-r1/review-run.json", receipt("sol", "gpt-5.6-sol"))
    rig.write("pr-7-sol-r2/review-run.json", failed("sol", "gpt-5.6-sol", verdict))
    result = merge_verb(rig)
    verb_refused(result, f"receipt_not_approved: {(rig.store / 'pr-7-sol-r2').resolve()}")
    assert f"lane=sol verdict={verdict}" in result.stdout


def test_a_crashed_receipt_with_no_served_model_refuses_by_name(rig):
    rig.both()
    doc = failed("claude-empirical", None, "crashed")
    rig.write("pr-7-claude-empirical-r2/review-run.json", doc)
    result = merge_verb(rig)
    verb_refused(result, "receipt_not_approved")
    assert "lane=claude-empirical verdict=crashed" in result.stdout


def test_a_stale_failed_receipt_does_not_block(rig):
    rig.both()
    rig.write("pr-7-sol-r2/review-run.json", failed("sol", None, "crashed", head=OTHER))
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


def adjudication(original_name, original_doc, verdict="approved", **changes):
    """The record `scripts/review adjudicate` writes for an unparseable receipt."""
    data = json.dumps(original_doc).encode("utf-8")
    doc = {key: value for key, value in original_doc.items() if key != "failure"}
    doc.update({
        "verdict": verdict,
        "open_bugs": 0 if verdict == "approved" else None,
        "raw_output_path": "/dev/null",
        "adjudicated_by": "seat-7",
        "adjudication_reason": "the raw output's last block reads APPROVE",
        "adjudicated_from": {
            "receipt": f"{original_name}/review-run.json",
            "sha256": hashlib.sha256(data).hexdigest(),
            "verdict": original_doc["verdict"],
            "reason": "x",
        },
    })
    for key, value in changes.items():
        if value is DROP:
            doc.pop(key, None)
        else:
            doc[key] = value
    return doc


def write_adjudicated(rig, original_verdict="unparseable", verdict="approved", **changes):
    rig.write("pr-7-claude-empirical-r1/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    original = failed("sol", "gpt-5.6-sol", original_verdict)
    rig.write("pr-7-sol-r1/review-run.json", original)
    rig.write(
        "pr-7-sol-r1-adjudicated/review-run.json",
        adjudication("pr-7-sol-r1", original, verdict, **changes),
    )


def test_an_adjudicated_unparseable_receipt_counts_as_its_lane(rig):
    write_adjudicated(rig)
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


def test_an_adjudicated_change_request_refuses_by_name(rig):
    write_adjudicated(rig, verdict="changes_requested")
    result = merge_verb(rig)
    verb_refused(result, "receipt_not_approved")
    assert "verdict=changes_requested (adjudicated;" in result.stdout


@pytest.mark.parametrize(
    "case",
    ["crashed-original", "wrong-digest", "other-head", "no-adjudicator", "outside-directory"],
)
def test_an_adjudication_that_does_not_match_its_receipt_refuses(rig, case):
    if case == "crashed-original":
        write_adjudicated(rig, original_verdict="crashed")
    elif case == "wrong-digest":
        write_adjudicated(rig, adjudicated_from={
            "receipt": "pr-7-sol-r1/review-run.json", "sha256": "0" * 64,
            "verdict": "unparseable", "reason": "x",
        })
    elif case == "other-head":
        write_adjudicated(rig, reviewed_head=OTHER)
    elif case == "no-adjudicator":
        write_adjudicated(rig, adjudicated_by=DROP)
    else:
        rig.write("pr-7-claude-empirical-r1/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
        original = failed("sol", "gpt-5.6-sol", "unparseable")
        rig.write("pr-7-sol-r1/review-run.json", original)
        rig.write("pr-7-sol-r9/review-run.json", adjudication("pr-7-sol-r1", original))
    verb_refused(merge_verb(rig), "receipt_adjudication_invalid")


# CR2. A carried harden finding a later round of its lane confirms fixed is no
# longer carried; a Hardening line never names the pull request being merged.


def test_resolved_carried_finding_needs_no_hardening_line(rig):
    """r1 hardened H; r2 names H in resolved_carried: no Hardening line for H."""
    carried = finding("a.sh", 1, "harden")
    result = gate(rig, rubric(GPT, carried=[carried], resolved_carried=[dict(carried)]))
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "resolved",
    [
        pytest.param(DROP, id="absent"),
        pytest.param([], id="empty"),
        pytest.param([finding("a.sh", 1, "harden", description="another finding")], id="unknown"),
        pytest.param([finding("a.sh", 2, "harden", description="finding at a.sh:1")], id="other-line"),
        pytest.param("a.sh:1", id="not-a-list"),
        pytest.param([{"file": "a.sh", "line": "1", "description": "finding at a.sh:1"}], id="bad-line"),
        pytest.param([["a.sh", 1, "finding at a.sh:1"]], id="not-an-object"),
    ],
)
def test_carried_finding_not_resolved_still_needs_its_line(rig, resolved):
    """A missing, malformed or unmatched resolved_carried entry drops nothing."""
    carried = finding("a.sh", 1, "harden")
    doc = rubric(GPT, carried=[carried], resolved_carried=resolved)
    result = gate(rig, doc)
    verb_refused(result, "harden_without_hardening_line")
    assert " a.sh:1 — finding at a.sh:1 " in result.stdout
    assert "a carried finding needs none once a settle command of its lane names it fixed; a blind round confirms no fix" in result.stdout
    rig2_body = hl("a.sh", 1)
    accepted = gate(rig, doc, body=rig2_body)
    assert accepted.returncode == 0, accepted.stdout


def test_resolved_carried_never_drops_this_rounds_own_harden_finding(rig):
    """Only a carried finding can be resolved; this round's harden finding keeps its line."""
    same = finding("a.sh", 1, "harden")
    result = gate(rig, rubric(GPT, [same], resolved_carried=[dict(same)]))
    verb_refused(result, "harden_without_hardening_line")


def test_one_lane_resolving_does_not_drop_the_other_lanes_carried_finding(rig):
    """Resolution is per lane: the other family still carries the finding."""
    carried = finding("a.sh", 1, "harden")
    result = gate(
        rig,
        rubric(GPT, carried=[carried], resolved_carried=[dict(carried)]),
        rubric(CLAUDE, carried=[carried]),
    )
    verb_refused(result, "harden_without_hardening_line")
    assert "claude/review-run.json a.sh:1 — " in result.stdout


# C10. A round 2 or later receipt partitions its carried findings into
# resolved_carried, standing_carried and unsettled_carried. Only
# resolved_carried drops a finding; the merge refusal names where each finding
# it lists was seen: raised, confirmed standing, left unsettled, or carried by
# a receipt with no settlement record.


def unsettled_clause(lane, round_text):
    return (
        f" [carried; {lane} {round_text} did not settle it: re-run the lane at {round_text} "
        "or adjudicate]"
    )


def test_each_harden_state_is_named_in_the_refusal(rig):
    """M1: own, standing, unsettled and no-record findings, one refusal, one clause each."""
    sol, claude = store_path(rig, "sol/review-run.json"), store_path(rig, "claude/review-run.json")
    own = finding("a.sh", 1, "harden", description="own a1")
    standing = finding("b.sh", 2, "harden", description="standing b2")
    unsettled = finding("c.sh", 3, "harden", description="unsettled c3")
    legacy = finding("d.sh", 4, "harden", description="no record d4")
    result = gate(
        rig,
        rubric(
            GPT, [own], carried=[standing], round=2,
            standing_carried=[dict(standing)], unsettled_carried=[],
        ),
        rubric(
            CLAUDE, carried=[unsettled, legacy], round=3,
            standing_carried=[], unsettled_carried=[dict(unsettled)],
        ),
    )
    verb_refused(result, "harden_without_hardening_line")
    assert result.stdout == (
        "harden_without_hardening_line: 4 harden findings have no Hardening line; "
        f"add all 4 in one body edit {HARDENING_TAIL}:\n"
        f"  {sol} a.sh:1 — own a1 [raised sol r2]\n"
        f"  {sol} b.sh:2 — standing b2 [carried; sol r2 confirmed standing]\n"
        f"  {claude} c.sh:3 — unsettled c3{unsettled_clause('claude-empirical', 'r3')}\n"
        f"  {claude} d.sh:4 — no record d4 [carried into claude-empirical r3; no settlement "
        "record (receipt predates it)]\n"
    )


def test_the_worst_state_across_lanes_is_named(rig):
    """M1b: standing in the Claude receipt, unsettled in the Sol one: one entry, Sol's state."""
    claude = store_path(rig, "claude/review-run.json")
    carried = finding("a.sh", 1, "harden")
    result = gate(
        rig,
        rubric(GPT, carried=[carried], round=2, unsettled_carried=[dict(carried)]),
        rubric(CLAUDE, carried=[carried], round=2, standing_carried=[dict(carried)]),
    )
    verb_refused(result, "harden_without_hardening_line")
    assert result.stdout == (
        f"harden_without_hardening_line: {claude} a.sh:1 — finding at a.sh:1"
        f"{unsettled_clause('sol', 'r2')} {HARDENING_TAIL}\n"
    )


@pytest.mark.parametrize("round_value", ["-", DROP, 0, True], ids=["dash", "absent", "zero", "bool"])
def test_a_round_that_is_not_a_count_prints_r_question_mark(rig, round_value):
    """M1c: the clause never raises on a receipt's round."""
    sol = store_path(rig, "sol/review-run.json")
    carried = finding("a.sh", 1, "harden")
    result = gate(rig, rubric(GPT, carried=[carried], round=round_value, unsettled_carried=[dict(carried)]))
    verb_refused(result, "harden_without_hardening_line")
    assert result.stdout == (
        f"harden_without_hardening_line: {sol} a.sh:1 — finding at a.sh:1"
        f"{unsettled_clause('sol', 'r?')} {HARDENING_TAIL}\n"
    )


def test_one_unsettled_finding_keeps_the_single_refusal_shape(rig):
    """M2: today's one-finding text, with the clause before the parenthesis."""
    sol = store_path(rig, "sol/review-run.json")
    carried = finding("a.sh", 1, "harden")
    result = gate(rig, rubric(GPT, carried=[carried], round=2, unsettled_carried=[dict(carried)]))
    verb_refused(result, "harden_without_hardening_line")
    assert result.stdout == (
        f"harden_without_hardening_line: {sol} a.sh:1 — finding at a.sh:1"
        f"{unsettled_clause('sol', 'r2')} {HARDENING_TAIL}\n"
    )


@pytest.mark.parametrize("state", ["unsettled_carried", "standing_carried"])
def test_an_unsettled_or_standing_finding_is_still_demanded(rig, state):
    """M3: only resolved_carried drops a finding; a Hardening line lets it merge."""
    carried = finding("a.sh", 1, "harden")
    doc = rubric(GPT, carried=[carried], round=2, resolved_carried=[], **{state: [dict(carried)]})
    verb_refused(gate(rig, doc), "harden_without_hardening_line")
    verb_ok(gate(rig, doc, body=hl("a.sh", 1)))


@pytest.mark.parametrize(
    ("standing", "unsettled"),
    [
        pytest.param("x", [1], id="not-lists"),
        pytest.param([{"file": "a.sh", "line": "1"}], {"a": 1}, id="bad-entries"),
        pytest.param(DROP, DROP, id="absent"),
    ],
)
def test_malformed_settlement_lists_read_as_no_record(rig, standing, unsettled):
    """M4: a malformed or missing list never refuses by itself; the finding is still demanded."""
    sol = store_path(rig, "sol/review-run.json")
    carried = finding("a.sh", 1, "harden")
    doc = rubric(GPT, carried=[carried], round=2, standing_carried=standing, unsettled_carried=unsettled)
    result = gate(rig, doc)
    verb_refused(result, "harden_without_hardening_line")
    assert result.stdout == (
        f"harden_without_hardening_line: {sol} a.sh:1 — finding at a.sh:1 "
        f"[carried into sol r2; no settlement record (receipt predates it)] {HARDENING_TAIL}\n"
    )
    verb_ok(gate(rig, doc, body=hl("a.sh", 1)))


# T3. An adjudicated round resolves a carried harden finding that the lane's
# verified output names on its `Resolved carried:` line, so merge-pr.sh needs
# no Hardening line for it; without that line the finding still needs one.


def carried_id_of(entry):
    digest = hashlib.sha256(entry["description"].encode("utf-8")).hexdigest()[:16]
    return f"{entry['file']}:{entry['line']}@{digest}"


def adjudicate_in_rig(rig, receipt_name, verdict="approved"):
    """`scripts/review adjudicate`, copied beside the rig's reader, on the rig's store."""
    review = rig.script.parent / "review"
    if not review.exists():
        shutil.copy2(receipt_rig.SOURCE / "review", review)
    return subprocess.run(
        [str(review), "adjudicate", "--scratch", str(rig.dir), "--receipt", receipt_name,
         "--verdict", verdict, "--reason", "the raw output's last block approves with no issues",
         "--by", "seat-7"],
        env=receipt_rig.env(rig.dir, SKILLS_UPSTREAM_DIR=None, LEDGER_AGENT=None),
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("resolves", [True, False], ids=["resolved", "unresolved"])
def test_an_adjudicated_round_resolves_a_carried_finding_at_merge(rig, resolves):
    carried = finding("a.sh", 1, "harden")
    # An output no adapter parses (it has no INTERVAL record).
    output = rig.dir / "pr-7-sol-r2.output.md"
    output.write_text(
        "## Verdict: APPROVE\n\n"
        + (f"Resolved carried: {carried_id_of(carried)}\n\n" if resolves else "")
        + "The review block ends here, cut short.\n",
        encoding="utf-8",
    )
    original = rubric(
        GPT, carried=[carried], verdict="unparseable", open_bugs=None, round=2,
        result_path=str(output), result_sha256=hashlib.sha256(output.read_bytes()).hexdigest(),
        resolved_carried=[],
        failure={
            "reason": "review_run_verdict_unparseable: adapter=claude-fresh cause=x",
            "exit_code": 0, "log_path": "/dev/null", "raw_output_path": "/dev/null",
        },
    )
    rig.write("pr-7-claude-empirical-r1/review-run.json", rubric(CLAUDE))
    rig.write("pr-7-sol-r2/review-run.json", original)
    done = adjudicate_in_rig(rig, "pr-7-sol-r2")
    assert done.returncode == 0, done.stderr
    record = json.loads((rig.store / "pr-7-sol-r2-adjudicated" / "review-run.json").read_text())
    assert record["resolved_carried"] == ([carried] if resolves else [])
    result = merge_verb(rig)
    if resolves:
        assert result.returncode == 0, result.stdout
    else:
        verb_refused(result, "harden_without_hardening_line")
        assert " a.sh:1 — finding at a.sh:1 " in result.stdout


# The pull request is example/repo#7 (URL): its own repository in any case.
SELF_TICKETS = ["#7", "example/repo#7", "EXAMPLE/REPO#7", "Example/repo#7"]


@pytest.mark.parametrize("ticket", SELF_TICKETS)
def test_hardening_line_naming_the_pull_request_itself_refuses(rig, ticket):
    """The ticket of a Hardening line is follow-up work, never PR #7 being merged."""
    result = gate(rig, rubric(GPT, [finding("a.sh", 3, "harden")]), body=f"Summary\n{hl('a.sh', 3, ticket)}\n")
    verb_refused(result, f"harden_self_referential_ticket: Hardening: a.sh:3 — {ticket} (the ticket is this pull request")
    # A self-referential line refuses even when it names no current finding.
    other = gate(rig, rubric(GPT), body=hl("b.sh", 9, ticket))
    verb_refused(other, "harden_self_referential_ticket")


@pytest.mark.parametrize(
    "ticket", ["#70", "#17", "EOR7", "other/repo#7", "example/other#7", "example/repo#70", "examples/repo#7"]
)
def test_hardening_line_naming_another_ticket_passes(rig, ticket):
    result = gate(rig, rubric(GPT, [finding("a.sh", 3, "harden")]), body=hl("a.sh", 3, ticket))
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("ticket", SELF_TICKETS)
def test_unrelated_update_refuses_a_self_referential_hardening_line(rig, ticket):
    repo, approved, head = unrelated_history(rig)
    stale_pair(rig, approved)
    result = ci9_result(rig, repo, head, body=hl("a.sh", 3, ticket))
    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: a harden_self_referential_ticket: Hardening: a.sh:3 — {ticket} "
        "(the ticket is this pull request; name the follow-up that tracks the finding)",
    )


def test_unrelated_update_accepts_another_repositorys_ticket_with_the_same_number(rig):
    repo, approved, head = unrelated_history(rig)
    stale_pair(rig, approved)
    result = ci9_result(rig, repo, head, body=hl("a.sh", 3, "other/repo#7"))
    assert_ci9_acceptance(result, rig, head)


@pytest.mark.parametrize("command", ["merge", "recheck"])
@pytest.mark.parametrize("ticket", ["EXAMPLE/repo#7", "other/repo#7"])
def test_merge_and_recheck_readers_compare_the_ticket_with_their_repository(rig, command, ticket):
    """Both receipt_gate entry points get the repository from their argv."""
    rig.both()
    rig.set_pr(body=hl("b.sh", 9, ticket))
    state = json.dumps(rig.state()).encode("utf-8")
    state1 = rig.dir / "state1.json"
    state1.write_bytes(state)
    files = rig.dir / "files.jsonl"
    files.write_text('["notes.md", null]\n')
    tail = ["--state1", str(state1), "--files-sha256", digest(["notes.md"])] if command == "recheck" else []
    result = reader_cli(rig, command, SHA, str(rig.store), "7", "--files", str(files), *tail,
                        "--owner", "example", "--repo", "repo", stdin=state)
    if ticket.startswith("other/"):
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert (result.returncode, result.stdout.decode()) == (
            2,
            f"harden_self_referential_ticket: Hardening: b.sh:9 — {ticket} (the ticket is this pull "
            "request; name the follow-up that tracks the finding)\n",
        )


# Both receipt_gate entry points bind the receipts on the head to the pull
# request's repository (current_receipts' pr_repo), as the READY gate does: a
# store shared across repositories never lets another repository's indexed
# clean pair, at the same number, head and file digest, lift the merge check or
# its recheck.
FOREIGN_REPO = "foreign/source"


def repository_pair(rig, recorded):
    """An indexed clean docs-tier pair on SHA for pull request 7, at the file
    list's digest, each receipt recording `recorded` as its pr_repo (DROP: none)."""
    for lane, model in (("claude-empirical", SONNET), ("sol", SOL)):
        rig.write(f"pr-7-{lane}-r1/review-run.json", tiered(lane, model, "docs", pr_repo=recorded))


def gate_reader(rig, command):
    """`review_receipts.py merge` or `recheck` for example/repo#7 at SHA, for one pull request."""
    state = json.dumps(rig.state()).encode("utf-8")
    state1 = rig.dir / "state1.json"
    state1.write_bytes(state)
    files = rig.dir / "files.jsonl"
    files.write_text('["notes.md", null]\n')
    tail = ["--state1", str(state1), "--files-sha256", digest(["notes.md"])] if command == "recheck" else []
    return reader_cli(rig, command, SHA, str(rig.store), "7", "--files", str(files), *tail,
                      "--owner", "example", "--repo", "repo", stdin=state)


@pytest.mark.parametrize("command", ["merge", "recheck"])
def test_merge_and_recheck_readers_refuse_a_pair_for_another_repository(rig, command):
    repository_pair(rig, FOREIGN_REPO)
    result = gate_reader(rig, command)
    assert (result.returncode, result.stdout.decode()) == (
        2, f"receipt_repo_mismatch: {FOREIGN_REPO} != {URL_REPO}\n",
    ), result.stdout + result.stderr


@pytest.mark.parametrize("command", ["merge", "recheck"])
@pytest.mark.parametrize("recorded", [URL_REPO, "Example/Repo"], ids=["same", "casefolded"])
def test_merge_and_recheck_readers_accept_a_pair_for_their_repository(rig, command, recorded):
    repository_pair(rig, recorded)
    result = gate_reader(rig, command)
    expected = (
        f"ok base=main base_oid={'c' * 40} files_sha256={digest(['notes.md'])}\n"
        if command == "merge" else "ok\n"
    )
    assert (result.returncode, result.stdout.decode()) == (0, expected), result.stdout + result.stderr


@pytest.mark.parametrize("command", ["merge", "recheck"])
@pytest.mark.parametrize("recorded", [DROP, "", None, 7], ids=["missing", "empty", "null", "number"])
def test_merge_and_recheck_readers_refuse_a_receipt_with_no_repository(rig, command, recorded):
    repository_pair(rig, recorded)
    result = gate_reader(rig, command)
    claude = (rig.store / "pr-7-claude-empirical-r1" / "review-run.json").resolve()
    assert (result.returncode, result.stdout.decode()) == (
        2, f"receipt_repo_unknown: {claude}\n",
    ), result.stdout + result.stderr


def test_merge_pr_refuses_a_pair_for_another_repository_and_merges_nothing(rig):
    repository_pair(rig, FOREIGN_REPO)
    result = merge_verb(rig)
    verb_refused(result, f"receipt_repo_mismatch: {FOREIGN_REPO} != {URL_REPO}")


# The unrelated-update fallback binds the same way (_target_receipts): after a
# main-only merge moves the head on, a clean pair another repository's pull
# request with this number left at the approved head never carries.
def unrelated_pair_run(rig, recorded):
    """The verbs at H for example/repo#7, the approved head A holding a clean
    pair whose pr_repo is `recorded` (DROP: none); returns (result, A, H)."""
    repo, approved, head = unrelated_history(rig)
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    files = [["scripts/tests/test_review_run.py", None]]
    rig.set_files(files)
    for lane, model in (("claude-empirical", SONNET), ("sol", SOL)):
        ci9_receipt(rig, lane, model, approved, 2, files=files, pr_repo=recorded)
    env = {"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")}
    return fallback_verbs(rig, sha=head, cwd=repo, extra_env=env), approved, head


def test_unrelated_update_fallback_refuses_a_pair_for_another_repository(rig):
    result, _, _ = unrelated_pair_run(rig, FOREIGN_REPO)
    assert_ci9_refusal(
        result, rig, f"unrelated_update_refused: a receipt_repo_mismatch: {FOREIGN_REPO} != {URL_REPO}"
    )


def test_unrelated_update_fallback_refuses_a_receipt_with_no_repository(rig):
    result, _, _ = unrelated_pair_run(rig, DROP)
    claude = (rig.store / "pr-7-claude-empirical-r2" / "review-run.json").resolve()
    assert_ci9_refusal(result, rig, f"unrelated_update_refused: a receipt_repo_unknown: {claude}")


@pytest.mark.parametrize("recorded", [URL_REPO, "Example/Repo"], ids=["same", "casefolded"])
def test_unrelated_update_fallback_accepts_a_pair_for_its_repository(rig, recorded):
    result, approved, head = unrelated_pair_run(rig, recorded)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(accepted_line(approved, head))


# LBH5. Condition (e) requires success for exactly the jobs the review runner
# treats as required, and accepts skipped only for the other jobs.

CI_RUN = {"GH_RUN_PATH": ".github/workflows/ci.yml", "GH_TWO_JOBS": "1"}


def test_unrelated_update_condition_e_accepts_a_skipped_non_required_job(rig):
    repo, approved, head = unrelated_history(rig, long_suite="valid")
    result = unrelated_after_update(rig, repo, approved, head, extra_env=CI_RUN)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert_unsuffixed(result)


def test_unrelated_update_condition_e_refuses_a_skipped_required_job(rig):
    repo, approved, head = unrelated_history(rig, long_suite="valid")
    result = unrelated_after_update(
        rig, repo, approved, head, extra_env={**CI_RUN, "CI_JOB_CONCLUSION": "skipped"}
    )
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: e workflow run 101 job test conclusion='skipped'"
    )


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "neutral", "null"])
def test_unrelated_update_condition_e_refuses_a_non_required_job_neither_success_nor_skipped(
    rig, conclusion
):
    repo, approved, head = unrelated_history(rig, long_suite="valid")
    result = unrelated_after_update(
        rig, repo, approved, head, extra_env={**CI_RUN, "GH_OTHER_JOB_CONCLUSION": conclusion}
    )
    verb_refused(result.gate, "receipt_stale_head")
    shown = "None" if conclusion == "null" else repr(conclusion)
    assert result.stdout.splitlines()[0] == (
        f"unrelated_update_refused: e workflow run 101 job other conclusion={shown}"
    )


def test_unrelated_update_condition_e_refuses_a_missing_required_job(rig):
    repo, approved, head = unrelated_history(rig, long_suite="extra")
    result = unrelated_after_update(rig, repo, approved, head, extra_env=CI_RUN)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: e workflow run 101 required job lint is missing"
    )


@pytest.mark.parametrize(
    ("long_suite", "run_path"),
    [
        pytest.param(None, ".github/workflows/ci.yml", id="no-inventory-at-head"),
        pytest.param("malformed", ".github/workflows/ci.yml", id="malformed-inventory"),
        pytest.param("no-long-tier", ".github/workflows/ci.yml", id="empty-long-tier"),
        pytest.param("valid", ".github/workflows/docs.yml", id="workflow-not-long-suite"),
        pytest.param("valid", None, id="run-names-no-path"),
    ],
)
def test_unrelated_update_condition_e_unresolved_required_set_refuses_a_skipped_job(
    rig, long_suite, run_path
):
    """With no required set every job must succeed, as before."""
    repo, approved, head = unrelated_history(rig, long_suite=long_suite)
    env = {"GH_TWO_JOBS": "1"}
    if run_path is not None:
        env["GH_RUN_PATH"] = run_path
    result = unrelated_after_update(rig, repo, approved, head, extra_env=env)
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == (
        "unrelated_update_refused: e workflow run 101 job other conclusion='skipped'"
    )


SKILLS_ADMITTED = "Long tier: gate reads this head"


def skills_run(lint="success", marker="success", test="success", other="skipped", lint_job=True):
    """A Skills CI run's jobs: the long job `test`, a non-required `other`, and the lint job."""
    jobs = [
        {"id": 201, "name": "test", "conclusion": test, "steps": []},
        {"id": 202, "name": "other", "conclusion": other, "steps": []},
    ]
    if lint_job:
        steps = [] if marker is None else [
            {"name": "Set up job", "conclusion": "success"},
            {"name": SKILLS_ADMITTED, "conclusion": marker},
        ]
        jobs.append({"id": 203, "name": "skills lints", "conclusion": lint, "steps": steps})
    return {"GH_RUN_PATH": ".github/workflows/skills-ci.yml", "GH_JOBS_JSON": json.dumps(jobs)}


def test_unrelated_update_condition_e_accepts_an_admitted_skills_run(rig):
    repo, approved, head = unrelated_history(rig, long_suite="skills")
    result = unrelated_after_update(rig, repo, approved, head, extra_env=skills_run())
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        pytest.param(
            {"lint": "skipped", "marker": None},
            "workflow run 101 job skills lints conclusion='skipped'",
            id="lint-skipped",
        ),
        pytest.param(
            {"marker": "skipped"},
            f"workflow run 101 job skills lints step {SKILLS_ADMITTED!r} conclusion='skipped'",
            id="admission-step-skipped",
        ),
        pytest.param(
            {"marker": None},
            f"workflow run 101 job skills lints has 0 steps named {SKILLS_ADMITTED!r}",
            id="admission-step-missing",
        ),
        pytest.param(
            {"lint_job": False},
            "workflow run 101 required job skills lints is missing",
            id="lint-missing",
        ),
    ],
)
def test_unrelated_update_condition_e_requires_the_skills_admission_job(rig, run, reason):
    """The long job is green; the run is still not one the review runner would accept."""
    repo, approved, head = unrelated_history(rig, long_suite="skills")
    result = unrelated_after_update(rig, repo, approved, head, extra_env=skills_run(**run))
    verb_refused(result.gate, "receipt_stale_head")
    assert result.stdout.splitlines()[0] == f"unrelated_update_refused: e {reason}"


def unrelated_without_ci(rig, repo, approved, head):
    """review_receipts.py unrelated --without-ci, as scripts/review runs it, with no CI run on the head."""
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    stale_pair(rig, approved)
    files_lines(rig)
    env = receipt_rig.env(
        rig.dir,
        PATH=f"{rig.bindir}:{os.environ['PATH']}",
        MERGE_TEST_DIR=str(rig.dir),
        MERGE_TEST_REAL_GIT=shutil.which("git"),
        MERGE_TEST_REPOSITORY=str(rig.dir / "origin.git"),
        GH_NO_RUNS="1",
    )
    return subprocess.run(
        [sys.executable, "-I", str(rig.script.parent / "review_receipts.py"), "unrelated", head,
         str(rig.store), "7", "--files", str(rig.dir / "files.lines"), "--owner", "example",
         "--repo", "repo", "--without-ci"],
        input=(rig.dir / "state.json").read_bytes(), env=env, capture_output=True, cwd=repo,
    )


def files_lines(rig):
    (rig.dir / "files.lines").write_text(
        "".join(json.dumps(pair) + "\n" for pair in json.loads((rig.dir / "files.json").read_text()))
    )


def test_unrelated_without_ci_accepts_conditions_a_to_d_before_any_ci_run(rig):
    repo, approved, head = unrelated_history(rig)
    result = unrelated_without_ci(rig, repo, approved, head)
    assert result.returncode == 0, result.stdout + result.stderr
    line = result.stdout.decode().strip()
    assert re.fullmatch(
        rf"ok unrelated approved={approved} head={head} conditions=a,b,c,d base=main "
        r"base_oid=[0-9a-f]{40} files_sha256=[0-9a-f]{64}",
        line,
    ), line
    # With CI checked the verb still needs (e): with no CI run on the head it refuses.
    merged = unrelated_after_update(rig, repo, approved, head, extra_env={"GH_NO_RUNS": "1"})
    assert merged.returncode == 2
    assert merged.stdout.splitlines()[0].startswith("unrelated_update_refused: e no workflow run")


def test_unrelated_without_ci_still_refuses_a_base_update_touching_a_pr_file(rig):
    # Rule (B) holds without CI too: a base mode change on a PR file refuses.
    repo, approved, head = unrelated_history(rig, overlap="mode")
    result = unrelated_without_ci(rig, repo, approved, head)
    assert result.returncode == 2
    assert result.stdout.decode().startswith(
        "unrelated_update_refused: c base update touches PR path(s):"
    ), result.stdout


def test_unrelated_without_ci_carries_an_empty_marker_on_an_identical_overlap(rig):
    repo, approved, head = unrelated_history(rig, overlap=True, empty_after=1)
    result = unrelated_without_ci(rig, repo, approved, head)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.decode().startswith(
        f"ok unrelated approved={approved} head={head} conditions=a,b,c,d "
    ), result.stdout


# WA-1: every refusal, and every confirmed merge, is one line of the refusal log.
REFUSAL_KEYS = {"time", "repo", "pr", "head", "reason", "stage"}
MERGED_KEYS = {"time", "repo", "pr", "head", "outcome"}
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def refusal_log(rig) -> list:
    path = rig.dir / receipt_rig.REFUSAL_LOG
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _refuse_at_store(rig):
    return rig.run(receipts=str(rig.dir / "absent-store"))


def _refuse_bad_url(rig):
    return rig.run(url="https://example.com/example/repo/pull/7")


def _refuse_bad_sha(rig):
    return rig.run(sha="abc")


def _refuse_temp_files(rig):
    rig.both()
    shim = rig.bindir / "mktemp"
    shim.write_text(MKTEMP_SHIM)
    shim.chmod(0o755)
    return rig.run(extra_env={"MKTEMP_FAIL_CALL": "1"})


def _refuse_first_read(rig):
    rig.both()
    return rig.run(extra_env={"GH_GRAPHQL_FAIL_CALL": "1", "GH_GRAPHQL_STATUS": "1"})


def _refuse_gate(rig):
    return rig.run()


def _refuse_final_read(rig):
    rig.both()
    return rig.run(extra_env={"GH_FILES_FAIL_CALL": "2", "GH_FILES_STATUS": "1"})


def _refuse_recheck(rig):
    rig.both()
    rig.set_state2(draft=True)
    return rig.run()


def _refuse_base_in_head(rig):
    rig.both()
    return rig.run(extra_env={"GH_BASE_STATUS": "1"})


def _refuse_intent_log(rig):
    one_family_docs(rig)
    (rig.dir / "single-family-docs-merges.log").mkdir()
    return rig.run()


# stage, setup, the reason's prefix, and which of repo/pr/head the run had
# validated when it refused (the rest are null).
REFUSAL_PATHS = {
    "store": ("store", _refuse_at_store, "receipt_", False, False),
    "url": ("arguments", _refuse_bad_url, "pr_url_invalid: ", False, False),
    "sha": ("arguments", _refuse_bad_sha, "sha_invalid: ", True, False),
    "temp": ("temp_files", _refuse_temp_files, "temp_file_unavailable: ", True, True),
    "read-1": ("first_read", _refuse_first_read, "pr_view_failed", True, True),
    "gate": ("gate", _refuse_gate, "receipt_missing", True, True),
    "final-read": ("final_read", _refuse_final_read, "pr_files_unresolved: ", True, True),
    "recheck": ("recheck", _refuse_recheck, "pr_draft_moved_before_merge", True, True),
    "base": ("base_in_head", _refuse_base_in_head, "base_compare_failed: ", True, True),
    "intent": ("intent_log", _refuse_intent_log, "single_family_log_unwritable: ", True, True),
}


@pytest.mark.parametrize("path", ["url", "sha", "temp"])
def test_each_refusal_appends_exactly_one_line(rig, path):
    stage, setup, prefix, named, pinned = REFUSAL_PATHS[path]
    result = setup(rig)
    assert result.returncode == 2, (result.stdout, result.stderr)
    entries = refusal_log(rig)
    assert len(entries) == 1, entries
    entry = entries[0]
    assert set(entry) == REFUSAL_KEYS, entry
    assert STAMP.fullmatch(entry["time"]), entry
    assert entry["stage"] == stage, entry
    assert entry["reason"].startswith(prefix), entry
    # The logged reason is exactly the one the refusal printed.
    assert result.stderr.endswith(f"merge-pr: refused: {entry['reason']}\n"), result.stderr
    assert (entry["repo"], entry["pr"]) == (("example/repo", 7) if named else (None, None)), entry
    assert entry["head"] == (SHA if pinned else None), entry


def test_a_merge_appends_one_merged_line(rig):
    stub_entry(rig)
    result = rig.run()
    assert result.returncode == 0, result.stderr
    entries = refusal_log(rig)
    assert len(entries) == 1, entries
    entry = entries[0]
    assert set(entry) == MERGED_KEYS, entry
    assert STAMP.fullmatch(entry["time"]), entry
    assert (entry["repo"], entry["pr"], entry["head"], entry["outcome"]) == (
        "example/repo", 7, SHA, "merged"
    )


def test_a_refusal_then_a_merge_pair_under_one_key(rig):
    stub_entry(rig, rc=2, stdout="", stderr="receipt_missing: no receipt\n")
    assert rig.run().returncode == 2
    stub_entry(rig)
    assert rig.run().returncode == 0
    entries = refusal_log(rig)
    assert [(e["repo"], e["pr"], e["head"]) for e in entries] == [("example/repo", 7, SHA)] * 2
    assert entries[0]["reason"].startswith("receipt_missing")
    assert entries[1]["outcome"] == "merged"


@pytest.mark.parametrize("rc", [1, 4])
def test_an_unfinished_merge_writes_no_line(rig, rc):
    """Only refuse() and a confirmed merge write: an unconfirmed outcome is neither."""
    stub_entry(rig, rc=rc)
    assert rig.run().returncode == 4
    assert refusal_log(rig) == []


def test_a_multi_line_reason_round_trips(rig):
    url = "https://example.com/\nsecond line of the reason"
    result = rig.run(url=url)
    assert result.returncode == 2
    entries = refusal_log(rig)
    assert len(entries) == 1, entries
    assert entries[0]["reason"] == f"pr_url_invalid: {url}"
    assert result.stderr == f"{RECEIPTS_WARNING}merge-pr: refused: pr_url_invalid: {url}\n"
    # One record per line: the newline is escaped inside the JSON string.
    assert len((rig.dir / receipt_rig.REFUSAL_LOG).read_text().splitlines()) == 1


def _spoil_refusal_log(rig, spoil):
    """A refusal-log path no line can be written to, and a check that none was."""
    if spoil == "parent-is-a-file":
        (rig.dir / "not-a-directory").write_text("")
        path = rig.dir / "not-a-directory" / "refusals.jsonl"
        return path, lambda: not path.exists()
    if spoil == "directory":
        path = rig.dir / "log-is-a-directory"
        path.mkdir()
        return path, lambda: list(path.iterdir()) == []
    if spoil == "read-only-file":
        # A full disk, simulated: the file exists and refuses every write.
        path = rig.dir / "read-only.jsonl"
        path.write_text("")
        path.chmod(0o444)
        return path, lambda: path.read_text() == ""
    target = rig.dir / "symlink-target.jsonl"
    target.write_text("")
    path = rig.dir / "symlinked.jsonl"
    path.symlink_to(target)
    return path, lambda: target.read_text() == ""


@pytest.mark.parametrize("spoil", ["parent-is-a-file", "directory", "read-only-file", "symlink"])
@pytest.mark.parametrize("path", ["gate", "base", "merged"])
def test_an_unwritable_refusal_log_changes_nothing(rig, path, spoil):
    """The same run, logged and then with the line dropped: exit code, stdout
    and stderr are byte-identical."""
    env = {"base": {"GH_BASE_STATUS": "1"}}.get(path, {})
    if path == "merged":
        stub_entry(rig)
    logged = rig.run(extra_env=env)
    assert logged.returncode == (0 if path == "merged" else 2), logged.stderr
    assert len(refusal_log(rig)) == 1
    bad, untouched = _spoil_refusal_log(rig, spoil)
    dropped = rig.run(extra_env={**env, "MERGE_PR_REFUSAL_LOG": str(bad)})
    assert (dropped.returncode, dropped.stdout, dropped.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )
    assert untouched()
    assert len(refusal_log(rig)) == 1


# A short write. A python3 shim first on PATH puts the logger alone (the
# python3 run whose arguments name the log) under RLIMIT_FSIZE, so only part of
# the line can land: Linux stops the write at the limit's offset, macOS caps a
# fresh append descriptor's write at the limit's byte count, and either way
# the next write fails with EFBIG. The log is never shortened: the fragment
# stays, and the next line closes it with a newline before its own record.
SHORT_WRITE_PREFIX = b'{"pad": "x"}\n'
SHORT_WRITE_LIMIT = len(SHORT_WRITE_PREFIX) + 8
SHORT_WRITE_SHIM = """#!{python}
import os, resource, sys
real = {real!r}
log, limit = os.environ.get("SHORT_WRITE_LOG"), os.environ.get("SHORT_WRITE_LIMIT")
if log and limit and log in sys.argv[1:]:
    hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]
    resource.setrlimit(resource.RLIMIT_FSIZE, (int(limit), hard))
os.execv(real, [real] + sys.argv[1:])
"""


@pytest.mark.parametrize("path", ["refused", "merged"])
def test_a_torn_tail_is_closed_by_the_next_line(rig, path):
    if path == "merged":
        stub_entry(rig)
    else:
        stub_entry(rig, rc=2, stdout="", stderr="receipt_missing: no receipt\n")
    shim = rig.bindir / "python3"
    shim.write_text(SHORT_WRITE_SHIM.format(python=sys.executable, real=shutil.which("python3")))
    shim.chmod(0o755)
    log = rig.dir / receipt_rig.REFUSAL_LOG
    limited = {"SHORT_WRITE_LOG": str(log), "SHORT_WRITE_LIMIT": str(SHORT_WRITE_LIMIT)}

    log.write_bytes(SHORT_WRITE_PREFIX)
    logged = rig.run()
    assert logged.returncode == (0 if path == "merged" else 2), logged.stderr
    written = log.read_bytes()
    assert written.startswith(SHORT_WRITE_PREFIX)
    # The record cannot fit under the limit, from either end.
    assert len(written) - len(SHORT_WRITE_PREFIX) > SHORT_WRITE_LIMIT

    log.write_bytes(SHORT_WRITE_PREFIX)
    short = rig.run(extra_env=limited)
    assert (short.returncode, short.stdout, short.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )
    # The fragment stays after the prior content, with no newline. Where the
    # limit bites differs by platform (Linux stops at the limit's offset, macOS
    # at its byte count), so only its shape is pinned: non-empty, and the
    # leading bytes of the record the unlimited run wrote. That record's keys
    # are sorted and "time" comes last, so the two agree up to the time value.
    torn = log.read_bytes()
    assert torn.startswith(SHORT_WRITE_PREFIX)
    fragment = torn[len(SHORT_WRITE_PREFIX):]
    full = written[len(SHORT_WRITE_PREFIX):]
    assert fragment and b"\n" not in fragment, torn
    assert full[: full.index(b'"time": ')].startswith(fragment), (fragment, full)

    # The next append closes the torn tail: prior content, the fragment, a
    # newline, then exactly one valid record on its own line.
    again = rig.run()
    assert (again.returncode, again.stdout, again.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )
    body = log.read_bytes()
    assert body.startswith(torn + b"\n"), body
    record = body[len(torn) + 1:]
    assert record.endswith(b"\n") and record.count(b"\n") == 1, body
    entry = json.loads(record)
    assert entry.get("outcome", entry.get("stage")) == (
        "merged" if path == "merged" else "entry"
    )


# A seam for the logger, first on PATH as python3. It does nothing unless
# SEAM_LOG names one of its arguments; then it runs that logger in-process with
# one patch, chosen by SEAM_MODE:
#  - foreign-append: the first write to the log lands half the line, a second
#    appender that takes no lock then adds SEAM_RECORD, and the next write
#    fails, leaving a complete record after the fragment.
#  - flock-as-linux: flock on a non-regular file succeeds, as it does on
#    Linux. macOS refuses flock on a FIFO, which would hide the regular-file
#    check behind the lock.
SEAM_SHIM = """#!{python}
import errno, fcntl, os, runpy, stat, sys
real = {real!r}
argv = sys.argv[1:]
log, mode = os.environ.get("SEAM_LOG"), os.environ.get("SEAM_MODE")
if not (log and mode and log in argv):
    os.execv(real, [real] + argv)
if mode == "foreign-append":
    target = os.stat(log)
    real_write = os.write
    calls = []

    def write(fd, data):
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != (target.st_dev, target.st_ino):
            return real_write(fd, data)
        calls.append(fd)
        if len(calls) > 1:
            raise OSError(errno.EFBIG, "File too large")
        written = real_write(fd, bytes(data[: len(data) // 2]))
        other = os.open(log, os.O_WRONLY | os.O_APPEND)
        try:
            real_write(other, os.environ["SEAM_RECORD"].encode())
        finally:
            os.close(other)
        return written

    os.write = write
else:
    real_flock = fcntl.flock

    def flock(fd, operation):
        try:
            return real_flock(fd, operation)
        except OSError as exc:
            if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP):
                raise
            if stat.S_ISREG(os.fstat(fd).st_mode):
                raise

    fcntl.flock = flock
if "-c" in argv:
    at = argv.index("-c")
    sys.argv = ["-c"] + argv[at + 2:]
    exec(compile(argv[at + 1], "<string>", "exec"), {{"__name__": "__main__"}})
else:
    sys.argv = argv
    runpy.run_path(argv[0], run_name="__main__")
"""


def _install_seam(rig):
    shim = rig.bindir / "python3"
    shim.write_text(SEAM_SHIM.format(python=sys.executable, real=shutil.which("python3")))
    shim.chmod(0o755)


def test_a_foreign_append_during_a_failed_write_survives(rig):
    """A writer that skips the lock appends a whole line after this writer's
    half line, then this writer's write fails. Nothing is cut: the prior
    content, this writer's fragment and the other line all stay."""
    stub_entry(rig, rc=2, stdout="", stderr="receipt_missing: no receipt\n")
    logged = rig.run()
    assert logged.returncode == 2, logged.stderr
    log = rig.dir / receipt_rig.REFUSAL_LOG
    foreign = '{"foreign": "a complete record"}\n'
    log.write_bytes(SHORT_WRITE_PREFIX)
    _install_seam(rig)
    raced = rig.run(extra_env={
        "SEAM_LOG": str(log), "SEAM_MODE": "foreign-append", "SEAM_RECORD": foreign,
    })
    assert (raced.returncode, raced.stdout, raced.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )
    body = log.read_bytes()
    assert body.startswith(SHORT_WRITE_PREFIX)
    assert body.endswith(foreign.encode())
    # This writer's half line is still there, between the two whole lines.
    fragment = body[len(SHORT_WRITE_PREFIX):-len(foreign)]
    assert fragment.startswith(b'{"head": ') and b"\n" not in fragment


def test_a_busy_log_lock_drops_the_line(rig):
    """Another appender holds the lock: the line is dropped, nothing waits,
    and exit code, stdout and stderr match the unlocked run."""
    import fcntl

    logged = rig.run()
    assert logged.returncode == 2, logged.stderr
    log = rig.dir / receipt_rig.REFUSAL_LOG
    before = log.read_bytes()
    assert len(before.splitlines()) == 1
    holder = os.open(log, os.O_RDONLY)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        busy = rig.run()
    finally:
        os.close(holder)
    assert log.read_bytes() == before
    assert (busy.returncode, busy.stdout, busy.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )


def test_a_fifo_log_with_a_reader_gets_nothing(rig):
    """A FIFO with a reader opens without error, so this reaches the
    regular-file check. The writer opens with O_NONBLOCK, so the open never
    waits on a FIFO; the reader is open first all the same."""
    stub_entry(rig, rc=2, stdout="", stderr="receipt_missing: no receipt\n")
    logged = rig.run()
    assert logged.returncode == 2, logged.stderr
    fifo = rig.dir / "refusals.fifo"
    os.mkfifo(fifo)
    _install_seam(rig)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        dropped = rig.run(extra_env={
            "MERGE_PR_REFUSAL_LOG": str(fifo), "SEAM_LOG": str(fifo),
            "SEAM_MODE": "flock-as-linux",
        })
        try:
            got = os.read(reader, 65536)
        except BlockingIOError:
            got = b""
    finally:
        os.close(reader)
    assert got == b""
    assert (dropped.returncode, dropped.stdout, dropped.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )


# The unrelated-update fallback and a single-family docs approval: a
# record-only docs PR approved by one Claude-family receipt at A, then updated
# from main at H with its own files unchanged, carries that approval only
# when its current files still pass single_family_docs and (a)-(e) hold.
def record_docs_history(rig, paths, *, workflows=True):
    """A docs PR over `paths` approved at A, then a main-only update merged in at H."""
    repo, _, _ = new_unrelated_repo(rig, "base\n", path=paths[0], workflows=workflows)
    for extra in paths[1:]:
        (repo / extra).parent.mkdir(parents=True, exist_ok=True)
        (repo / extra).write_text("base\n")
    if len(paths) > 1:
        repo_git(repo, "add", ".")
        repo_git(repo, "commit", "--amend", "--no-edit")
        repo_git(repo, "push", "--force", "origin", "main")
    repo_git(repo, "switch", "-c", "pr")
    for path in paths:
        (repo / path).write_text("base\nreviewed\n")
    approved = commit_all(repo, "reviewed docs")
    repo_git(repo, "push", "-u", "origin", "pr")
    repo_git(repo, "switch", "main")
    (repo / "base.txt").write_text("base updated\n")
    commit_all(repo, "main-only update")
    repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-edit", "main")
    head = repo_git(repo, "rev-parse", "HEAD")
    repo_git(repo, "push", "origin", "pr")
    return repo, approved, head


def docs_receipt(rig, head, paths, round_number=1, **fields):
    """One Claude-family docs-tier receipt at `head` over `paths`, as the runner writes it."""
    files = [[path, None] for path in paths]
    rig.set_files(files)
    return ci9_receipt(
        rig, "claude-empirical", SONNET, head, round_number, files=files, review_tier="docs", **fields
    )


def docs_fallback(rig, repo, head, *, url=URL, extra_env=None):
    """The verbs at H for the pull request `url`, fetching from the fixture repository."""
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    env = {"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git"), **(extra_env or {})}
    slug = url.removeprefix("https://github.com/").split("/pull/")[0]
    env["MERGE_TEST_URL_GIT"] = f"https://github.com/{slug}.git"
    return fallback_verbs(rig, sha=head, url=url, cwd=repo, extra_env=env)


def reader_unrelated(rig, repo, head, *extra):
    """review_receipts.py unrelated at H, on the first state read."""
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    files_lines(rig)
    env = receipt_rig.env(
        rig.dir,
        PATH=f"{rig.bindir}:{os.environ['PATH']}",
        MERGE_TEST_DIR=str(rig.dir),
        MERGE_TEST_REAL_GIT=shutil.which("git"),
        MERGE_TEST_REPOSITORY=str(rig.dir / "origin.git"),
        GH_NO_RUNS="1",
    )
    return subprocess.run(
        [sys.executable, "-I", str(rig.script.parent / "review_receipts.py"), "unrelated", head,
         str(rig.store), "7", "--files", str(rig.dir / "files.lines"), "--owner", "example",
         "--repo", "repo", *extra],
        input=(rig.dir / "state.json").read_bytes(), env=env, capture_output=True, cwd=repo,
    )


def test_single_family_docs_approval_carries_over_a_main_only_update(rig):
    repo, approved, head = record_docs_history(rig, ["roadmaps/x.md"])
    docs_receipt(rig, approved, ["roadmaps/x.md"])

    result = docs_fallback(rig, repo, head)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert result.stdout.endswith(" single_family_docs\n"), result.stdout


@pytest.mark.parametrize(
    "paths",
    [["roadmaps/x.md", "docs/notes.md"], ["roadmaps/x.md", "src/app.py"]],
    ids=["non-record-doc", "code-file"],
)
def test_single_family_docs_approval_does_not_carry_when_a_current_file_is_not_record_only(rig, paths):
    repo, approved, head = record_docs_history(rig, paths)
    docs_receipt(rig, approved, paths)

    result = docs_fallback(rig, repo, head)

    assert_ci9_refusal(result, rig, APPROVED_HEAD_MISSING)


def test_topics_approval_does_not_carry_outside_the_foundry_repository(rig):
    repo, approved, head = record_docs_history(rig, ["topics/x.md"])
    docs_receipt(rig, approved, ["topics/x.md"])

    result = docs_fallback(rig, repo, head)

    assert_ci9_refusal(result, rig, APPROVED_HEAD_MISSING)


def test_topics_approval_carries_in_the_foundry_repository_with_no_workflow(rig):
    repo, approved, head = record_docs_history(rig, ["topics/x.md"], workflows=False)
    docs_receipt(rig, approved, ["topics/x.md"], pr_repo=FOUNDRY)

    result = docs_fallback(rig, repo, head, url=FOUNDRY_URL, extra_env={"GH_NO_RUNS": "1"})

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e-noci '), result.stdout
    assert result.stdout.endswith(" single_family_docs\n"), result.stdout


def test_single_claude_receipt_that_fails_the_one_family_exception_still_refuses(rig):
    # A receipt with no tier is not a docs receipt the exception counts.
    repo, approved, head = record_docs_history(rig, ["roadmaps/x.md"])
    docs_receipt(rig, approved, ["roadmaps/x.md"], tier=DROP)

    result = docs_fallback(rig, repo, head)

    assert_ci9_refusal(
        result,
        rig,
        "unrelated_update_refused: a receipt_one_family_only: have claude, need claude and gpt "
        f"on {approved} (stale: 0)",
    )


def test_two_family_docs_approval_takes_the_exact_path_without_the_suffix(rig):
    repo, approved, head = record_docs_history(rig, ["roadmaps/x.md"])
    docs_receipt(rig, approved, ["roadmaps/x.md"])
    ci9_receipt(rig, "sol", SOL, approved, 1, files=[["roadmaps/x.md", None]], review_tier="docs")

    result = docs_fallback(rig, repo, head)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(accepted_line(approved, head)), result.stdout
    assert_unsuffixed(result)


def test_unrelated_without_ci_names_a_single_family_docs_approval(rig):
    repo, approved, head = record_docs_history(rig, ["roadmaps/x.md"])
    docs_receipt(rig, approved, ["roadmaps/x.md"])

    result = reader_unrelated(rig, repo, head, "--without-ci")

    assert result.returncode == 0, result.stdout + result.stderr
    line = result.stdout.decode().strip()
    assert re.fullmatch(
        rf"ok unrelated approved={approved} head={head} conditions=a,b,c,d base=main "
        r"base_oid=[0-9a-f]{40} files_sha256=[0-9a-f]{64} single_family_docs",
        line,
    ), line


# Owner decision 2026-11-03: in a repository with no workflow file at the head,
# condition (e) is met by unchanged PR files and a clean merge-tree.
@pytest.mark.parametrize("workflows", [False, "readme"], ids=["absent", "no-workflow-file"])
def test_no_workflow_head_meets_e_with_unchanged_files_and_a_clean_merge_tree(rig, workflows):
    repo, approved, head = unrelated_history(rig, workflows=workflows)

    result = unrelated_after_update(rig, repo, approved, head, extra_env={"GH_NO_RUNS": "1"})

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e-noci '), result.stdout
    assert_unsuffixed(result)
    assert not any("/actions/runs" in arg for call in rig.calls() for arg in call)


def test_no_workflow_head_refuses_when_a_pr_file_changed_since_the_approved_head(rig):
    # The base edits the PR's own file; (b)-(d) carry it, CI is what would read it.
    repo, approved, head = unrelated_history(rig, overlap=True, workflows=False)

    result = unrelated_after_update(rig, repo, approved, head, extra_env={"GH_NO_RUNS": "1"})

    assert_ci9_refusal(
        result,
        rig,
        "unrelated_update_refused: e no workflow at the head, and the pull request's files "
        f"changed between the approved head {approved} and the head",
    )


def test_no_workflow_head_refuses_a_merge_tree_conflict_with_the_base(rig):
    repo, approved, head = unrelated_history(rig, workflows=False)
    repo_git(repo, "switch", "main")
    target = repo / "scripts" / "tests" / "test_review_run.py"
    target.write_text(target.read_text().replace("line02\n", "line02-main\n"))
    base_tip = commit_all(repo, "conflicting base update")
    repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "pr")

    result = unrelated_after_update(rig, repo, approved, head, extra_env={"GH_NO_RUNS": "1"})

    assert_ci9_refusal(
        result,
        rig,
        f"unrelated_update_refused: e no workflow at the head, and merge-tree of the head and the "
        f"base {base_tip} reports a conflict",
    )


def test_workflow_path_that_is_not_a_directory_refuses_e(rig):
    repo, approved, head = unrelated_history(rig, workflows="file")

    result = unrelated_after_update(rig, repo, approved, head, extra_env={"GH_NO_RUNS": "1"})

    assert_ci9_refusal(
        result, rig, "unrelated_update_refused: e .github/workflows at the head is not a directory"
    )


def test_head_with_a_workflow_and_no_run_still_refuses_e(rig):
    repo, approved, head = unrelated_history(rig)

    result = unrelated_after_update(rig, repo, approved, head, extra_env={"GH_NO_RUNS": "1"})

    assert_ci9_refusal(
        result, rig, f"unrelated_update_refused: e no workflow run on {head}"
    )


# Foundry #343's receipts: both families approved A clean (Claude round 6, Sol
# round 4); after a main-only update to H, an update-only Claude round 7
# approved H, and Sol round 5 at H requested changes with no counted block
# finding, so its open_bugs is unknown. This pins today's behaviour: the
# ordinary gate refuses at H itself, and merge-pr.sh never enters the
# fallback; asked directly, the fallback refuses on the same receipt, which
# its condition (a) reads as the nearest exact pair and on the chain.
def test_unknown_open_bugs_receipt_at_the_head_refuses_before_and_inside_the_fallback(rig):
    repo, approved, head = unrelated_history(rig, workflows=False)
    files = [["scripts/tests/test_review_run.py", None]]
    rig.set_files(files)
    ci9_receipt(rig, "claude-empirical", SONNET, approved, 6, files=files)
    ci9_receipt(rig, "sol", SOL, approved, 4, files=files)
    ci9_receipt(rig, "claude-empirical", SONNET, head, 7, files=files)
    unknown = ci9_receipt(
        rig, "sol", SOL, head, 5, files=files, verdict="changes_requested", bugs=None
    )

    result = ci9_result(rig, repo, head)

    verb_refused(result.gate, f"receipt_open_bugs_unknown: {unknown}")

    direct = reader_unrelated(rig, repo, head)
    assert direct.returncode == 2, direct.stdout + direct.stderr
    assert direct.stdout.decode().strip() == (
        f"unrelated_update_refused: a receipt_open_bugs_unknown: {unknown}"
    )


# Foundry #343 after the runner records a nit-only change request as open_bugs
# 0: the receipt above, written before that, stays unknown (the reader never
# re-derives a count). Re-running the Sol lane at the same round 5 replaces it;
# when that rerun again requests changes over its one nit (on a file outside
# the pull request), the ordinary gate at H passes, and the fallback never runs.
def test_nit_only_sol_rerun_at_the_head_merges_through_the_ordinary_gate(rig):
    # The head has a workflow file: the direct path's run check refuses one
    # with none (test_a_head_with_no_workflow_file_refuses_unchecked_head).
    repo, approved, head = unrelated_history(rig, workflows=True)
    files = [["scripts/tests/test_review_run.py", None]]
    rig.set_files(files)
    ci9_receipt(rig, "claude-empirical", SONNET, approved, 6, files=files)
    ci9_receipt(rig, "sol", SOL, approved, 4, files=files)
    ci9_receipt(rig, "claude-empirical", SONNET, head, 7, files=files)
    nit = finding("docs/outside-the-pr.md", 12, "nit")
    ci9_receipt(
        rig, "sol", SOL, head, 5, files=files, verdict="changes_requested", bugs=0,
        severity_rubric="v2", findings=[nit], cells={"block": 0, "harden": 0, "nit": 1},
        hardened_carried=[],
    )

    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    result = merge_verb(rig, sha=head, cwd=repo,
                        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})

    verb_ok(result)


# CV2. The merge gate's reading of the reconcile's receipt fields.


def finding_id(entry):
    digest = hashlib.sha256(entry["description"].encode("utf-8")).hexdigest()[:16]
    return f"{entry['file']}:{entry['line']}@{digest}"


def harden_repeat(root_line=7, repeat_line=12):
    """Round 1's harden finding at f.py:7, carried into round 2 at :12 after a five-line
    shift, and round 2's own harden finding at :12, a residual of it: one root."""
    first = finding("f.py", root_line, "harden", description="the cache is read twice")
    root = finding_id(first)
    carried = {**first, "line": repeat_line, "residual_root": root}
    repeat = {
        **finding("f.py", repeat_line, "harden", description="a double read of the cache"),
        "residual_of": root, "residual_root": root, "match": "mapped-line", "touched": False,
    }
    return rubric(GPT, [repeat], carried=[carried], round=2)


def test_harden_repeat_needs_its_own_line_beside_the_carried_entrys(rig):
    """A carried harden finding and this round's re-raise of it share a root, yet each
    needs its own Hardening line: the carried entry's round-1 line at the root's locator
    leaves the re-raise refused by name. Two lines naming one ticket pass."""
    result = gate(rig, harden_repeat(), body=hl("f.py", 7))
    verb_refused(result, "harden_without_hardening_line")
    assert "f.py:12 — a double read of the cache" in result.stdout, result.stdout
    assert "harden findings have no Hardening line" not in result.stdout
    accepted = gate(rig, harden_repeat(), body=hl("f.py", 7) + "\n" + hl("f.py", 12))
    assert accepted.returncode == 0, accepted.stdout


def test_harden_repeat_without_a_line_names_both(rig):
    """With no line the refusal names the carried entry and its re-raise, one each."""
    result = gate(rig, harden_repeat())
    verb_refused(result, "harden_without_hardening_line")
    assert "2 harden findings have no Hardening line" in result.stdout, result.stdout
    assert "f.py:12 — a double read of the cache" in result.stdout, result.stdout
    assert "f.py:12 — the cache is read twice" in result.stdout, result.stdout


def test_a_new_harden_finding_beside_a_hardened_one_needs_its_own_line(rig):
    """The reconcile matches by position alone, so a new harden finding at :43 that it
    maps to the root of a carried, already-hardened finding at :42 is not that finding:
    the carried entry's line at :42 does not cover it."""
    prior = finding("scripts/x.py", 42, "harden", description="the write skips fsync before rename")
    root = finding_id(prior)
    new = {
        **finding("scripts/x.py", 43, "harden", description="an unset HOME variable crashes the loader"),
        "residual_of": root, "residual_root": root, "match": "mapped-line", "touched": False,
    }
    doc = rubric(GPT, [new], carried=[{**prior, "residual_root": root}], round=2)
    result = gate(rig, doc, body=hl("scripts/x.py", 42))
    verb_refused(result, "harden_without_hardening_line")
    assert "scripts/x.py:43 — an unset HOME variable crashes the loader" in result.stdout, result.stdout
    assert "harden findings have no Hardening line" not in result.stdout
    accepted = gate(rig, doc, body=hl("scripts/x.py", 42) + "\n" + hl("scripts/x.py", 43))
    assert accepted.returncode == 0, accepted.stdout


def test_unrelated_harden_findings_still_need_a_line_each(rig):
    """Two first raises at one locator need two lines."""
    one = finding("f.py", 7, "harden", description="first")
    two = finding("f.py", 7, "harden", description="second")
    result = gate(rig, rubric(GPT, [one, two]), body=hl("f.py", 7))
    verb_refused(result, "harden_without_hardening_line")


@pytest.mark.parametrize("with_carried", [pytest.param(False, id="no-carry"), pytest.param(True, id="carried")])
def test_two_harden_findings_matched_to_one_root_need_a_line_each(rig, with_carried):
    """Two harden findings of one round at :41 and :44, both reconciled to the earlier
    finding at :42, are two findings: one Hardening line at :41 leaves :44 without its
    line. With the earlier finding carried too, it pairs with neither: it needs a third
    line, at :42."""
    prior = finding("scripts/x.py", 42, "harden", description="the earlier finding")
    root = finding_id(prior)
    match = {"residual_of": root, "residual_root": root, "match": "mapped-line", "touched": False}
    one = {**finding("scripts/x.py", 41, "harden", description="the write skips fsync"), **match}
    two = {**finding("scripts/x.py", 44, "harden", description="an unset variable crashes"), **match}
    carried = [{**prior, "residual_root": root}] if with_carried else []
    doc = rubric(GPT, [one, two], carried=carried, round=2)
    result = gate(rig, doc, body=hl("scripts/x.py", 41))
    verb_refused(result, "harden_without_hardening_line")
    assert "scripts/x.py:44 — an unset variable crashes" in result.stdout, result.stdout
    if with_carried:
        assert "2 harden findings have no Hardening line" in result.stdout, result.stdout
        assert "scripts/x.py:42 — the earlier finding" in result.stdout, result.stdout
    else:
        assert "harden findings have no Hardening line" not in result.stdout
    both = hl("scripts/x.py", 41) + "\n" + hl("scripts/x.py", 44)
    if with_carried:
        short = gate(rig, doc, body=both)
        verb_refused(short, "harden_without_hardening_line")
        assert "scripts/x.py:42 — the earlier finding" in short.stdout, short.stdout
        assert "harden findings have no Hardening line" not in short.stdout
        both += "\n" + hl("scripts/x.py", 42)
    accepted = gate(rig, doc, body=both)
    assert accepted.returncode == 0, accepted.stdout


# Hardening lines are assigned to harden findings by a maximum matching, never
# first-come in read order. A carried entry has two locators (its current line,
# then its root's id); taking its current line first must not starve a finding
# whose only locator is that line while the carried entry's root line sits free.

FIRST_RAISE = finding("scripts/x.py", 40, "harden", description="the lock is dropped before the write")
FIRST_ROOT = finding_id(FIRST_RAISE)
CARRIED_AT_42 = {**FIRST_RAISE, "line": 42, "residual_root": FIRST_ROOT}
REPEAT_AT_42 = {
    **finding("scripts/x.py", 42, "harden", description="the write races the lock release"),
    "residual_of": FIRST_ROOT, "residual_root": FIRST_ROOT, "match": "mapped-line", "touched": False,
}
OWN_AT_42 = finding("scripts/x.py", 42, "harden", description="an unset HOME variable crashes the loader")
PARTNERS = {"re-raise": REPEAT_AT_42, "unrelated": OWN_AT_42}
BOTH_LINES = hl("scripts/x.py", 40) + "\n" + hl("scripts/x.py", 42)
LINE_42 = hl("scripts/x.py", 42)
ORDERS = [pytest.param(True, id="carried-first"), pytest.param(False, id="own-first")]


def seen_as(entry, state, lane):
    return {**entry, "seen_lane": lane, "seen_round": 2, "seen_state": state}


def unhardened(reader, body, *receipts):
    """refuse_unhardened over (receipt path, harden entries) pairs in the order given:
    the refusal text, or None when every finding has a line."""
    try:
        reader.refuse_unhardened(body, [(path, None, 0, entries) for path, entries in receipts])
    except reader.Refusal as refusal:
        return str(refusal)
    return None


def one_receipt(partner, carried_first):
    entries = [seen_as(CARRIED_AT_42, "carried", "sol"), seen_as(PARTNERS[partner], "own", "sol")]
    return [("sol/review-run.json", entries if carried_first else entries[::-1])]


def two_receipts(partner, carried_first):
    claude = ("claude/review-run.json", [seen_as(CARRIED_AT_42, "carried", "claude-empirical")])
    sol = ("sol/review-run.json", [seen_as(PARTNERS[partner], "own", "sol")])
    return [claude, sol] if carried_first else [sol, claude]


def names_exactly_one(refusal, partner):
    assert refusal is not None and refusal.startswith("harden_without_hardening_line: "), refusal
    assert "harden findings have no Hardening line" not in refusal, refusal
    named = [entry["description"] for entry in (CARRIED_AT_42, PARTNERS[partner]) if entry["description"] in refusal]
    assert len(named) == 1, refusal


@pytest.mark.parametrize("carried_first", ORDERS)
@pytest.mark.parametrize("partner", sorted(PARTNERS))
@pytest.mark.parametrize("layout", [one_receipt, two_receipts], ids=["one-receipt", "two-receipts"])
def test_hardening_lines_are_matched_whatever_the_read_order(reader, layout, partner, carried_first):
    """A carried entry (now :42, first raised at :40) and a finding at :42 (its re-raise,
    or an unrelated one), with lines at :40 and :42, pass in either read order, in one
    receipt or across two: the carried entry takes :40 and the other finding :42."""
    assert unhardened(reader, BOTH_LINES, *layout(partner, carried_first)) is None


@pytest.mark.parametrize("carried_first", ORDERS)
@pytest.mark.parametrize("partner", sorted(PARTNERS))
@pytest.mark.parametrize("layout", [one_receipt, two_receipts], ids=["one-receipt", "two-receipts"])
def test_one_line_at_42_still_leaves_one_finding_refused(reader, layout, partner, carried_first):
    """With only the :42 line, one of the two findings has no line in any assignment:
    the refusal names exactly one finding, in either read order."""
    names_exactly_one(unhardened(reader, LINE_42, *layout(partner, carried_first)), partner)


def carried_and_partner_receipts(partner, carried_in):
    """The carried entry in one family's receipt and its partner at :42 in the other's.
    The gate reads the claude receipt first, so carried_in="claude" reads the carried
    entry first."""
    carried = [{**CARRIED_AT_42}]
    own = [{**PARTNERS[partner]}]
    if carried_in == "claude":
        return rubric(GPT, own, round=2), rubric(CLAUDE, carried=carried, round=2)
    return rubric(GPT, carried=carried, round=2), rubric(CLAUDE, own, round=2)


def gate_one_short_then_both(rig, partner, sol_doc, claude_doc=None):
    """Only the :42 line refuses exactly one finding; lines at :40 and :42 merge."""
    short = gate(rig, sol_doc, claude_doc, body=LINE_42)
    verb_refused(short, "harden_without_hardening_line")
    assert "harden findings have no Hardening line" not in short.stdout, short.stdout
    named = [entry["description"] for entry in (CARRIED_AT_42, PARTNERS[partner]) if entry["description"] in short.stdout]
    assert len(named) == 1, short.stdout
    accepted = gate(rig, sol_doc, claude_doc, body=BOTH_LINES)
    assert accepted.returncode == 0, accepted.stdout


@pytest.mark.parametrize("partner", sorted(PARTNERS))
def test_gate_matches_lines_within_one_receipt(rig, partner):
    """Through the gate, one receipt carrying the entry and holding its partner at :42
    (the gate lists a receipt's own findings before its carried ones)."""
    doc = rubric(GPT, [{**PARTNERS[partner]}], carried=[{**CARRIED_AT_42}], round=2)
    gate_one_short_then_both(rig, partner, doc)


@pytest.mark.parametrize("carried_in", ["claude", "sol"])
@pytest.mark.parametrize("partner", sorted(PARTNERS))
def test_gate_matches_lines_across_two_receipts(rig, partner, carried_in):
    """Through the gate, the carried entry in one family's receipt and its partner at :42
    in the other's, in both receipt orders."""
    gate_one_short_then_both(rig, partner, *carried_and_partner_receipts(partner, carried_in))


def carried_block_receipt(**changes):
    block = finding("lib/p.py", 7, "block", description="the unchecked path")
    doc = rubric(GPT, round=2)
    doc.update({
        "blocks_carried": [{**block, "residual_root": finding_id(block)}],
        "cells": {"block": 1, "harden": 0, "nit": 0},
        "open_bugs": 1,
        "nits_carried": [],
        "reconcile_base": "a" * 40,
        "reconcile_diff_sha256": "b" * 64,
        "blind_violated": [],
    })
    doc.update(changes)
    return doc


def test_a_carried_block_is_an_open_bug_at_merge(rig):
    """S1: an earlier block finding no later round repeated is an open BUG of the
    current receipt, whatever its lane's verdict says."""
    verb_refused(gate(rig, carried_block_receipt()), "open_bug_without_waiver")


def test_a_carried_block_left_out_of_the_counts_refuses(rig):
    """cells.block must count the carried blocks as well as this round's own."""
    doc = carried_block_receipt(cells={"block": 0, "harden": 0, "nit": 0}, open_bugs=0)
    verb_refused(gate(rig, doc), "receipt_contradictory")


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        pytest.param({"nits_carried": [{**finding("a.py", 1, "nit"), "repeats": 0, "residual_root": None}]},
                     "nits_carried[0] repeats=0", id="repeats-zero"),
        pytest.param({"nits_carried": [{**finding("a.py", 1, "nit"), "residual_root": "a.py:1@" + "0" * 16}]},
                     "nits_carried[0] repeats=None", id="repeats-missing"),
        pytest.param({"nits_carried": [{**finding("a.py", 1, "nit"), "repeats": 1}]},
                     "nits_carried[0] residual_root=None", id="root-missing"),
        pytest.param({"nits_carried": [{**finding("a.py", 1, "block"), "repeats": 1, "residual_root": "a.py:1@" + "0" * 16}]},
                     "nits_carried[0] cell='block'", id="nit-carry-holds-a-block"),
        pytest.param({"blind_violated": "x.output.md"}, "blind_violated='x.output.md'", id="blind-not-a-list"),
        pytest.param({"reconcile_diff_sha256": "short"}, "reconcile_diff_sha256='short'", id="digest-short"),
        pytest.param({"reconcile_base": "HEAD"}, "reconcile_base='HEAD'", id="base-not-a-sha"),
    ],
)
def test_malformed_reconcile_fields_refuse(rig, changes, named):
    """Every new receipt field has a shape, and a malformed one refuses by name."""
    result = gate(rig, carried_block_receipt(**changes))
    verb_refused(result, "receipt_findings_unparseable")
    assert named in result.stdout, result.stdout


@pytest.mark.parametrize(
    ("entry", "named"),
    [
        pytest.param({"residual_of": "f.py:7"}, "residual_of='f.py:7'", id="id-without-digest"),
        pytest.param({"residual_of": "f.py:7@" + "0" * 16, "match": "nearby", "touched": True,
                      "residual_root": "f.py:7@" + "0" * 16}, "match='nearby'", id="unknown-match-reason"),
        pytest.param({"residual_of": "f.py:7@" + "0" * 16, "match": "same-hunk", "touched": "yes",
                      "residual_root": "f.py:7@" + "0" * 16}, "touched='yes'", id="touched-not-a-bool"),
        pytest.param({"residual_of": "f.py:7@" + "0" * 16, "match": None, "touched": None,
                      "residual_root": "f.py:7@" + "0" * 16}, "residual_of=", id="match-missing"),
        pytest.param({"residual_ambiguous": []}, "residual_ambiguous=[]", id="empty-ambiguity"),
    ],
)
def test_malformed_match_fields_refuse(rig, entry, named):
    doc = rubric(GPT, [{**finding("f.py", 12, "nit"), **entry}], round=2)
    result = gate(rig, doc)
    verb_refused(result, "receipt_findings_unparseable")
    assert named in result.stdout, result.stdout


def test_a_repeat_and_a_fresh_report_of_one_finding_need_one_line(rig):
    """The root dedupe keeps the (file, line, description) dedupe: one lane's repeat
    (rooted at an earlier raise) and the other lane's first report of the same
    finding are one finding."""
    shared = finding("f.py", 12, "harden", description="a double read of the cache")
    rooted = {
        **shared, "residual_of": "f.py:7@" + "0" * 16, "residual_root": "f.py:7@" + "0" * 16,
        "match": "mapped-line", "touched": False,
    }
    result = gate(rig, rubric(GPT, [rooted], round=2), rubric(CLAUDE, [shared]), body=hl("f.py", 12))
    assert result.returncode == 0, result.stdout


# CV3. The merge gate re-derives every stored cell from its entry's tags with
# cell(), and verifies a `repeat_untouched` demotion itself against the lane's
# round N-1 receipt at reconcile_base in the same store. No runner turn clears a
# carried block, so any `fixed_by_delta` entry refuses.

CV3_HOW = "the delta now checks the second line"
SOL_MODELS = {"requested_model": "openai-codex/gpt-5.6-sol", "served_model": "gpt-5.6-sol"}


def same_answer(ident, **changes):
    return {"answer": "same", "prior": ident, **SOL_MODELS, **changes}


def round_one_entry(**changes):
    """Round 1's nit at f.py:7, stored nit under lane/gate tags (an earlier table's cell)."""
    return {**finding("f.py", 7, "nit", reach="lane", breaks="gate", description="the earlier finding"), **changes}


def demoted(prior, **changes):
    """Round 2's block re-raise at f.py:7, demoted to the prior's cell on `same`."""
    ident = finding_id(prior)
    entry = {
        **finding("f.py", 7, "block", description="the guard reads the wrong field"),
        "cell": prior["cell"], "cell_reason": "repeat_untouched",
        "residual_of": ident, "residual_root": ident, "match": "mapped-line", "touched": False,
        "reconcile": same_answer(ident),
    }
    entry.update(changes)
    return entry


def blind(doc, base=OTHER, **fields):
    """A round 2 or later receipt's reconcile fields."""
    doc.update({"reconcile_base": base, "reconcile_diff_sha256": "b" * 64, "blind_violated": [], **fields})
    return doc


def demotion_store(rig, entry=None, prior=None, prior_head=OTHER, write_prior=True, body="ok"):
    """Round 1 (at OTHER) and round 2 (at SHA) of the Sol lane, and a Claude approval."""
    prior = prior or round_one_entry()
    entry = entry or demoted(prior)
    if write_prior:
        rig.write("pr-7-sol-r1/review-run.json", rubric(GPT, [prior], head=prior_head, round=1))
    rig.write("pr-7-sol-r2/review-run.json", blind(rubric(GPT, [entry], round=2)))
    rig.write("pr-7-claude-empirical-r1/review-run.json", rubric(CLAUDE))
    rig.set_pr(body=body)
    return merge_verb(rig)


def test_gate_recomputes_the_demotion(rig):
    """D6: a repeat_untouched entry answered `same`, with no round 1 receipt at its
    reconcile_base in the store, refuses by name."""
    result = demotion_store(rig, write_prior=False)
    verb_refused(result, "receipt_contradictory")
    assert "findings f.py:7 repeat_untouched unverifiable (no round 1 receipt of lane sol" in result.stdout


def test_a_complete_store_merges_the_demotion(rig):
    """D6's negative control: the same receipt with its round 1 receipt merges."""
    result = demotion_store(rig)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    ("entry", "prior", "named"),
    [
        pytest.param(
            demoted(round_one_entry(), reconcile=same_answer(finding_id(round_one_entry()), answer="worse", how=CV3_HOW)),
            None, "no recorded Reconcile: same answer", id="answer-worse",
        ),
        pytest.param(
            {key: value for key, value in demoted(round_one_entry()).items() if key != "reconcile"},
            None, "no recorded Reconcile: same answer", id="answer-missing",
        ),
        pytest.param(None, round_one_entry(cell_reason="unprobed"), "is unprobed", id="prior-unprobed"),
        pytest.param(None, round_one_entry(breaks="data"), "breaks gate, prior data", id="breaks-differ"),
        pytest.param(
            demoted(round_one_entry(), reach="user"), None, "reach user above prior lane", id="reach-raised",
        ),
        pytest.param(
            demoted(round_one_entry(), cell="harden"), None, "names no harden entry", id="other-cell",
        ),
        pytest.param(
            demoted(round_one_entry(), reconcile=same_answer("f.py:9@" + "0" * 16)), None,
            "is not residual_of", id="prior-is-not-residual-of",
        ),
        pytest.param(
            demoted(round_one_entry(), breaks="docs"), round_one_entry(breaks="docs"),
            "its tags give nit, not block", id="tags-never-blocked",
        ),
    ],
)
def test_an_unverifiable_demotion_refuses(rig, entry, prior, named):
    """The gate re-derives each condition the runner checked: the answer, the prior's
    cell at round N-1, not unprobed, the same breaks, no raised reach, and a finding
    whose own tags blocked."""
    prior = prior or round_one_entry()
    result = demotion_store(rig, entry=entry or demoted(prior), prior=prior)
    verb_refused(result, "receipt_contradictory")
    assert "repeat_untouched unverifiable" in result.stdout and named in result.stdout, result.stdout


def test_a_prior_at_another_head_does_not_verify_the_demotion(rig):
    """The round 1 receipt must be the one at the round's reconcile_base."""
    result = demotion_store(rig, prior_head="c" * 40)
    verb_refused(result, "receipt_contradictory")
    assert "no round 1 receipt of lane sol at reconcile_base" in result.stdout


def chain_store(rig, *, second_entry=None, first=True):
    """Round 1 harden at f.py:7 (at OTHER), round 2's demoted re-raise (at "c"*40), and
    round 3 (at SHA) carrying it in hardened_carried."""
    prior = round_one_entry(cell="harden")
    entry = demoted(prior)
    if first:
        rig.write("pr-7-sol-r1/review-run.json", rubric(GPT, [prior], head=OTHER, round=1))
    rig.write("pr-7-sol-r2/review-run.json", blind(rubric(GPT, [second_entry or entry], head="c" * 40, round=2)))
    carried = {key: value for key, value in entry.items() if key not in ("residual_of", "match", "touched")}
    rig.write("pr-7-sol-r3/review-run.json", blind(rubric(GPT, carried=[carried], round=3), base="c" * 40))
    rig.write("pr-7-claude-empirical-r1/review-run.json", rubric(CLAUDE))
    rig.set_pr(body=hl("f.py", 7))
    return merge_verb(rig)


def test_a_carried_demotion_verifies_back_to_its_round(rig):
    """A harden entry demoted at round 2 and carried at round 3 verifies through round
    2's own finding against round 1."""
    result = chain_store(rig)
    assert result.returncode == 0, result.stdout


def test_a_carried_demotion_without_its_round_refuses(rig):
    """The carried entry's round 2 finding is no demotion: the carry refuses."""
    plain = {**finding("f.py", 7, "block", description="the guard reads the wrong field")}
    result = chain_store(rig, second_entry=plain)
    verb_refused(result, "receipt_contradictory")
    assert "hardened_carried f.py:7 repeat_untouched unverifiable (round 2 of lane sol raised no verified entry" in result.stdout


@pytest.mark.parametrize(
    ("name", "entry"),
    [
        pytest.param("findings", finding("f.py", 7, "nit", reach="lane", breaks="gate"), id="findings"),
        pytest.param("hardened_carried", finding("f.py", 7, "harden", reach="lane", breaks="gate"), id="hardened-carried"),
        pytest.param("findings", finding("f.py", 7, "harden", reach="owner", breaks="data", evidence="read") | {"cell_reason": "unprobed"}, id="reason-not-computed"),
    ],
)
def test_gate_recomputes_every_cell(rig, name, entry):
    """D10 (F2): an entry whose tags give another cell than the one stored refuses."""
    doc = rubric(GPT, [entry] if name == "findings" else [], carried=[entry] if name != "findings" else [])
    result = gate(rig, doc, body=hl("f.py", 7))
    verb_refused(result, "receipt_contradictory")
    assert f"{name} f.py:7 cell=" in result.stdout and ", its tags give cell=" in result.stdout, result.stdout


def test_a_carried_block_whose_tags_give_harden_refuses(rig):
    """D10 over blocks_carried: a stored block whose owner/data tags give harden."""
    block = finding("lib/p.py", 7, "block", reach="owner", breaks="data")
    doc = carried_block_receipt(blocks_carried=[{**block, "residual_root": finding_id(block)}])
    result = gate(rig, doc, body=WAIVER_BODY)
    verb_refused(result, "receipt_contradictory")
    assert "blocks_carried lib/p.py:7 cell=block cell_reason=None, its tags give cell=harden" in result.stdout


def guard_drift_entry(**changes):
    return {**finding("scripts/review", 7, "harden", reach="lane", breaks="evidence"), **changes}


@pytest.mark.parametrize("latest_stale", [False, True], ids=["superseded", "latest"])
@pytest.mark.parametrize("fallback", [False, True], ids=["same-head", "unrelated-update"])
def test_guard_list_drift_full_store_keeps_latest_strict(rig, latest_stale, fallback):
    if fallback:
        repo, approved, head = unrelated_history(rig)
        rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"), body=hl("scripts/review", 7))
        rig.set_files([["scripts/tests/test_review_run.py", None]])
    else:
        approved = head = SHA
        repo = rig.dir
        rig.set_pr(body=hl("scripts/review", 7))
    for number in (1, 2):
        entries = [guard_drift_entry()] if number == 1 or latest_stale else []
        document = rubric(GPT, entries, head=approved, round=number)
        if fallback:
            document = {**tiered("sol", SOL, "code", files=rig.files), **document, "served_model": SOL}
        rig.write(f"pr-7-sol-r{number}/review-run.json", document)
    partner = rubric(CLAUDE, head=approved)
    if fallback:
        partner = {**tiered(*CLAUDE, "code", files=rig.files), **partner}
    rig.write("pr-7-claude-empirical-r1/review-run.json", partner)
    if fallback:
        result = unrelated_verb(rig, sha=head, cwd=repo,
                                extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})
    else:
        result = merge_verb(rig)
    if latest_stale:
        assert result.returncode == 2, result.stdout
        assert ("unrelated_update_refused: a receipt_contradictory" if fallback else
                "receipt_contradictory") in result.stdout
        assert "pr-7-sol-r2/review-run.json" in result.stdout
    else:
        assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("verdict", ["approved", "crashed"])
def test_guard_list_drift_other_head_never_supersedes_at_gate(rig, verdict):
    rig.write("pr-7-sol-r1/review-run.json", rubric(GPT, [guard_drift_entry()], round=1))
    rig.write("pr-7-sol-r2/review-run.json", rubric(GPT, head=OTHER, round=2, verdict=verdict))
    rig.write("pr-7-claude-empirical-r1/review-run.json", rubric(CLAUDE))
    rig.set_pr(body=hl("scripts/review", 7))
    verb_refused(merge_verb(rig), "receipt_contradictory")


def test_guard_list_drift_crashed_same_head_refuses_at_gate(rig):
    rig.write("pr-7-sol-r1/review-run.json", rubric(GPT, [guard_drift_entry()], round=1))
    rig.write("pr-7-sol-r2/review-run.json", rubric(GPT, round=2, verdict="crashed"))
    rig.write("pr-7-claude-empirical-r1/review-run.json", rubric(CLAUDE))
    rig.set_pr(body=hl("scripts/review", 7))
    verb_refused(merge_verb(rig), "receipt_not_approved")


@pytest.mark.parametrize("successor", ["approved", "changes_requested", "other-head", "crashed", "unreadable"])
def test_guard_list_drift_gate_successor_must_be_counted(reader, successor):
    earlier = rubric(GPT, [guard_drift_entry()], round=1)
    later = rubric(GPT, round=2)
    if successor == "other-head":
        later["reviewed_head"] = OTHER
    elif successor == "crashed":
        later["verdict"] = "crashed"
    elif successor == "unreadable":
        later["cells"] = {}
    elif successor == "changes_requested":
        later = rubric(GPT, [finding("lib/p.py", 7, "harden")], round=2)
    peers = [("sol", earlier), ("sol", later)]
    if successor in ("approved", "changes_requested"):
        reader.refuse_cell_contradictions("earlier", earlier, "sol", peers)
    else:
        with pytest.raises(reader.Refusal, match="receipt_contradictory:"):
            reader.refuse_cell_contradictions("earlier", earlier, "sol", peers)


@pytest.mark.parametrize("successor", ["same-head", "other-head", "crashed", "unreadable"])
def test_guard_list_drift_unrelated_successor_must_be_counted(rig, reader, successor):
    earlier = rubric(GPT, [guard_drift_entry()], round=1)
    later = rubric(GPT, round=2)
    if successor == "other-head":
        later["reviewed_head"] = OTHER
    elif successor == "crashed":
        later["verdict"] = "crashed"
    elif successor == "unreadable":
        later["cells"] = {}
    rig.write("pr-7-sol-r1/review-run.json", earlier)
    rig.write("pr-7-sol-r2/review-run.json", later)
    target = reader._target_receipts(str(rig.store), 7, URL_REPO)
    entry = next(item for item in target if item["doc"]["round"] == 1)
    if successor == "same-head":
        assert reader._unrelated_receipt(
            entry, counted=False, required="code", culprits=[], digest="0" * 64,
        )[0] == 0
    else:
        with pytest.raises(reader.Refusal, match="unrelated_update_refused: a receipt_contradictory:"):
            reader._unrelated_receipt(
                entry, counted=False, required="code", culprits=[], digest="0" * 64,
            )


def test_guard_list_drift_only_gate_counted_peers_can_supersede(reader):
    earlier = rubric(GPT, [guard_drift_entry()], round=1)
    later = rubric(GPT, round=2)
    with pytest.raises(reader.Refusal, match="receipt_contradictory:"):
        reader.refuse_cell_contradictions(
            "earlier", earlier, "sol", [("sol", earlier), ("sol", later)],
            superseding_peers=[("sol", earlier)],
        )


@pytest.mark.parametrize("case", ["other-cell", "reason", "reverse", "read", "other-lane", "other-pr", "other-repo", "same-round"])
def test_guard_list_drift_acceptance_is_only_the_superseded_pair(reader, case):
    entry = guard_drift_entry()
    changes = {
        "other-cell": {"breaks": "gate"},
        "reason": {"cell_reason": "unprobed"},
        "reverse": {"cell": "block", "file": "lib/p.py"},
        "read": {"evidence": "read"},
    }
    entry.update(changes.get(case, {}))
    earlier = rubric(GPT, [entry], round=1)
    later = rubric(GPT, round=2)
    peer_lane = "sol"
    if case == "other-lane":
        peer_lane = "codex"
    elif case == "other-pr":
        later["pr"] = 8
    elif case == "other-repo":
        later["pr_repo"] = "other/repo"
    elif case == "same-round":
        later["round"] = 1
    with pytest.raises(reader.Refusal, match="receipt_contradictory:"):
        reader.refuse_cell_contradictions("earlier", earlier, "sol", [("sol", earlier), (peer_lane, later)])


def test_guard_list_drift_read_evidence_stays_unprobed(reader):
    entry = guard_drift_entry(evidence="read", cell_reason="unprobed")
    document = rubric(GPT, [entry])
    reader.refuse_cell_contradictions("latest", document, "sol", [("sol", document)])


def note(description, weight):
    return {
        "file": "f.py", "line": 3, "description": description, "severity": "info",
        "reach": None, "reach_reason": None, "breaks": None, "evidence": None,
        "cell": "nit", "cell_reason": "minor-note", "if_minor": False, "fix": None, "weight": weight,
    }


@pytest.mark.parametrize(
    ("description", "weight", "ok"),
    [
        pytest.param("the wording is stale [weight: m/l/h]", {"importance": "m", "effort": "l", "risk": "h"}, True, id="weight-read"),
        pytest.param("the wording is stale", None, True, id="no-weight"),
        pytest.param("the wording is stale", {"importance": "m", "effort": "l", "risk": "h"}, False, id="weight-not-in-text"),
        pytest.param("the wording is stale [weight: m/l/h]", None, False, id="weight-dropped"),
        pytest.param("the wording is stale [weight: h/l/h]", {"importance": "m", "effort": "l", "risk": "h"}, False, id="weight-changed"),
        pytest.param("the wording is stale [weight: M/l/h]", None, False, id="weight-not-exact"),
    ],
)
def test_a_minor_note_weight_is_reread_from_its_description(rig, description, weight, ok):
    """D10's minor-note sub-case (CV1b): the gate trusts no stored weight, it re-reads it."""
    result = gate(rig, rubric(GPT, [note(description, weight)]))
    if ok:
        assert result.returncode == 0, result.stdout
    else:
        verb_refused(result, "receipt_contradictory")
        assert "findings f.py:3 minor-note weight" in result.stdout, result.stdout


def settled(block, **settle):
    record = {"answer": "fixed", "how": CV3_HOW, **SOL_MODELS}
    record.update(settle)
    return {**block, "residual_root": finding_id(block), "settle": record}


def fixed_receipt(entry):
    return carried_block_receipt(
        blocks_carried=[], cells={"block": 0, "harden": 0, "nit": 0}, open_bugs=0, fixed_by_delta=[entry],
    )


FIXED_REFUSAL = "fixed_by_delta lib/p.py:7 (no runner turn clears a carried block)"
UNCHECKED = finding("lib/p.py", 7, "block", description="the unchecked path")


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(settled(UNCHECKED), id="settle-fixed"),
        pytest.param({**UNCHECKED, "residual_root": finding_id(UNCHECKED)}, id="no-settle"),
    ],
)
def test_a_fixed_by_delta_entry_refuses_whatever_its_answer(rig, entry):
    """No runner turn clears a carried block, so a receipt carrying a fixed_by_delta
    entry refuses, even one with a recorded `Settle: fixed — <how>`."""
    result = gate(rig, fixed_receipt(entry))
    verb_refused(result, "receipt_contradictory")
    assert FIXED_REFUSAL in result.stdout, result.stdout


def test_a_legacy_receipt_with_a_fixed_by_delta_entry_refuses(rig):
    """The refusal does not wait for severity_rubric: a receipt with no rubric that
    carries a fixed_by_delta entry refuses too."""
    doc = {**receipt(*GPT), "fixed_by_delta": [settled(UNCHECKED)]}
    result = gate(rig, doc)
    verb_refused(result, "receipt_contradictory")
    assert FIXED_REFUSAL in result.stdout, result.stdout


def test_a_fixed_by_delta_value_that_is_not_a_list_refuses(rig):
    """Any non-empty fixed_by_delta refuses, list or not."""
    result = gate(rig, carried_block_receipt(fixed_by_delta=settled(UNCHECKED)), body=WAIVER_BODY)
    verb_refused(result, "receipt_contradictory")
    assert FIXED_REFUSAL in result.stdout, result.stdout


@pytest.mark.parametrize(
    ("record", "named"),
    [
        pytest.param({"answer": "maybe", "prior": "f.py:7@" + "0" * 16, **SOL_MODELS}, "reconcile answer='maybe'", id="answer"),
        pytest.param({"answer": "same", "prior": "f.py:7", **SOL_MODELS}, "reconcile prior='f.py:7'", id="prior"),
        pytest.param({"answer": "worse", "prior": "f.py:7@" + "0" * 16, **SOL_MODELS}, "reconcile how with answer='worse'", id="worse-without-how"),
        pytest.param({"answer": "worse", "prior": "f.py:7@" + "0" * 16, "how": "too short", **SOL_MODELS},
                     "reconcile how: explanation under 20 characters", id="how-too-short"),
        pytest.param({"answer": None, "prior": "f.py:7@" + "0" * 16, **SOL_MODELS}, "reconcile reason with answer=None", id="null-without-reason"),
        pytest.param({"answer": "same", "prior": "f.py:7@" + "0" * 16, "requested_model": "m"}, "reconcile missing served_model", id="model-missing"),
        pytest.param({"answer": "same", "prior": "f.py:7@" + "0" * 16, "extra": 1, **SOL_MODELS}, "reconcile unknown key extra", id="unknown-key"),
    ],
)
def test_a_malformed_reconcile_record_refuses(rig, record, named):
    """Every reconcile record has a shape; a malformed one refuses by name."""
    entry = {**finding("f.py", 7, "block"), "reconcile": record}
    result = gate(rig, rubric(GPT, [entry]), body=WAIVER_BODY)
    verb_refused(result, "receipt_findings_unparseable")
    assert named in result.stdout, result.stdout


def test_the_carry_forward_path_recomputes_cells_too(reader):
    """I4: the unrelated-update fallback validates each receipt through
    _unrelated_receipt, which re-derives its cells as the exact gate does."""
    doc = rubric(GPT, [finding("f.py", 7, "nit", reach="lane", breaks="gate")])
    entry = {"path": "pr-7-sol-r1/review-run.json", "doc": doc, "family": "gpt", "lane": "sol", "peers": [("sol", doc)]}
    with pytest.raises(reader.Refusal) as refusal:
        reader._unrelated_receipt(entry, counted=False, required="docs", culprits=[], digest="0" * 64)
    assert str(refusal.value).startswith("unrelated_update_refused: a receipt_contradictory: ")


def test_a_carried_demotion_whose_own_round_is_unverifiable_refuses(rig):
    """The carried entry's round 2 demotion names round 1, which is not in the store:
    the carry is no better verified than the demotion it repeats."""
    result = chain_store(rig, first=False)
    verb_refused(result, "receipt_contradictory")
    assert "hardened_carried f.py:7 repeat_untouched unverifiable (round 2 of lane sol raised no verified entry" in result.stdout


# CV4. The merge gate never reads the divergence verdict or the D waiver: the
# receipt walk skips every divergence/pr-<digits>-waiver.json, whichever pull
# request it names, so a store holding waivers, even ones outside the waiver
# grammar, merges on the receipts alone; any other name under divergence/ refuses.

@pytest.mark.parametrize("rule", ["D", "B"])
def test_the_merge_gate_never_reads_the_divergence_waiver(rig, rule):
    rig.both()
    waiver = rig.store / "divergence" / "pr-7-waiver.json"
    waiver.parent.mkdir()
    waiver.write_text(json.dumps({"rule": rule, "pr": 7, "round": 1}), encoding="utf-8")
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


def test_the_merge_gate_skips_another_prs_divergence_waiver(rig):
    """Merging 7 from a store that also holds pull request 8's waiver (one store,
    many pull requests): the file is skipped, never read, and 7 merges."""
    rig.both()
    waiver = rig.store / "divergence" / "pr-8-waiver.json"
    waiver.parent.mkdir()
    waiver.write_text(json.dumps({"rule": "D", "pr": 7, "round": 1}), encoding="utf-8")
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


def test_the_merge_gate_refuses_a_near_miss_waiver_name(rig):
    """A name under divergence/ that is not pr-<digits>-waiver.json in full is an
    unknown file, refused by the first store check before any gh call."""
    rig.both()
    waiver = rig.store / "divergence" / "pr-7-waiver.json.json"
    waiver.parent.mkdir()
    waiver.write_text(json.dumps({"rule": "D", "pr": 7, "round": 1}), encoding="utf-8")
    result = merge_verb(rig)
    verb_refused(result, "receipt_unrecognised")
    assert "/divergence/pr-7-waiver.json.json (only review-run.json" in result.stdout


# The open_bug_without_waiver refusal names a block finding with no file:line
# as `-:-` then `(unlocated: waiver only)`: it can never be settled, so a waiver
# is its only path. A located finding's refusal is byte-identical to before.

WAIVER_EXAMPLE = (
    " (a waiver line reads: Waiver: <repo-relative-path>:<line>"
    " — <reason of 20+ characters>, the separator an em dash)"
)
UNLOCATED_1309 = (
    Path(__file__).resolve().parent / "fixtures" / "unlocated-bug" / "pr-1309-claude-empirical-r2.json"
)


def refusal_line(result) -> str:
    (line,) = [line for line in result.stdout.splitlines() if "open_bug_without_waiver" in line]
    return line


def test_unlocated_block_is_named_waiver_only(rig):
    """A tagged block finding with no file and no line is named `-:- (unlocated: waiver only)`."""
    result = gate(rig, rubric(GPT, [finding(None, None, "block")]))
    verb_refused(result, "open_bug_without_waiver")
    assert refusal_line(result) == (
        "open_bug_without_waiver: %s -:- (unlocated: waiver only)%s"
        % (store_path(rig, "sol/review-run.json"), WAIVER_EXAMPLE)
    ), result.stdout


def test_unlocated_harden_made_block_is_named_waiver_only(rig, reader):
    """A harden finding with no locator lands as an `unlocated` block; it is named the same way."""
    cell, reason = reader.cell("owner", "data", "probed", False, False)
    assert (cell, reason) == ("block", "unlocated")
    entry = dict(finding(None, None, "block", "owner", "data"), cell_reason=reason)
    result = gate(rig, rubric(GPT, [entry]))
    verb_refused(result, "open_bug_without_waiver")
    assert "sol/review-run.json -:- (unlocated: waiver only) (a waiver line reads" in result.stdout


def test_unlocated_carried_block_is_named_waiver_only(rig):
    """A carried block with no locator is an open BUG of the current receipt and is named."""
    block = finding(None, None, "block", description="carried with no locator")
    result = gate(rig, carried_block_receipt(blocks_carried=[block]))
    verb_refused(result, "open_bug_without_waiver")
    assert "sol/review-run.json -:- (unlocated: waiver only) (a waiver line reads" in result.stdout


@pytest.mark.parametrize(
    ("file", "line"),
    [
        pytest.param(None, 4, id="no-file"),
        pytest.param("", 4, id="empty-file"),
        pytest.param("a.sh", None, id="no-line"),
    ],
)
def test_partly_located_block_is_named_unlocated(rig, file, line):
    """A finding missing only its file, or only its line, is unlocated too."""
    result = gate(rig, rubric(GPT, [unreadable(file, line, "untagged")]))
    verb_refused(result, "open_bug_without_waiver")
    assert "sol/review-run.json -:- (unlocated: waiver only) cell_reason=untagged (" in result.stdout


def test_unlocated_unreadable_bug_is_named_once(rig):
    """An unreadable BUG with no locator is both the first unreadable BUG and an
    unlocated block: it is named once."""
    result = gate(rig, rubric(GPT, [unreadable(None, None, "untagged")]))
    verb_refused(result, "open_bug_without_waiver")
    assert refusal_line(result) == (
        "open_bug_without_waiver: %s -:- (unlocated: waiver only) cell_reason=untagged%s"
        % (store_path(rig, "sol/review-run.json"), WAIVER_EXAMPLE)
    ), result.stdout


def test_located_block_refusal_is_byte_identical(rig):
    """A located tagged block: the refusal names its receipt alone, as before."""
    result = gate(rig, rubric(GPT, [finding("a.sh", 1, "block")]))
    verb_refused(result, "open_bug_without_waiver")
    assert refusal_line(result) == "open_bug_without_waiver: %s%s" % (
        store_path(rig, "sol/review-run.json"), WAIVER_EXAMPLE,
    ), result.stdout
    assert "unlocated" not in result.stdout


def test_located_unreadable_bug_refusal_is_byte_identical(rig):
    """A located BUG whose tags could not be read: `<file>:<line> cell_reason=...`, as before."""
    result = gate(rig, rubric(GPT, [unreadable("scripts/review", 93, "untagged")]))
    verb_refused(result, "open_bug_without_waiver")
    assert refusal_line(result) == (
        "open_bug_without_waiver: %s scripts/review:93 cell_reason=untagged%s"
        % (store_path(rig, "sol/review-run.json"), WAIVER_EXAMPLE)
    ), result.stdout
    assert "unlocated" not in result.stdout


def test_every_unlocated_block_of_the_open_receipts_is_named(rig):
    """The first unreadable BUG is named as before, then every unlocated block of
    every open receipt, in store order, each once."""
    sol = rubric(GPT, [
        unreadable("scripts/review", 93, "untagged"),
        finding(None, None, "block", description="sol with no locator"),
        unreadable(None, None, "tag_invalid"),
    ])
    claude = rubric(CLAUDE, [finding(None, None, "block", description="claude with no locator")])
    result = gate(rig, sol, claude)
    verb_refused(result, "open_bug_without_waiver")
    named = refusal_line(result).split("open_bug_without_waiver: ", 1)[1]
    sol_path, claude_path = store_path(rig, "sol/review-run.json"), store_path(rig, "claude/review-run.json")
    # The store is read in path order, claude/ before sol/: the first unreadable
    # BUG, then the unlocated blocks of claude's receipt, then sol's.
    assert named == "; ".join([
        "%s scripts/review:93 cell_reason=untagged" % sol_path,
        "%s -:- (unlocated: waiver only)" % claude_path,
        "%s -:- (unlocated: waiver only)" % sol_path,
        "%s -:- (unlocated: waiver only) cell_reason=tag_invalid" % sol_path,
    ]) + WAIVER_EXAMPLE, named


def test_unlocated_block_takes_the_waiver_path(rig):
    """Waiver only: a waiver line lifts an unlocated block as it lifts any open BUG."""
    result = gate(rig, rubric(GPT, [finding(None, None, "block")]), body=WAIVER_BODY)
    assert result.returncode == 0, result.stdout


def test_1309_receipt_names_its_three_unlocated_blocks(reader):
    """The 1309 Claude r2 receipt: its first unreadable BUG (located) is named as
    before, then its three unlocated blocks, each `-:- (unlocated: waiver only)`."""
    doc = json.loads(UNLOCATED_1309.read_text(encoding="utf-8"))
    path = "store/pr-1309-claude-empirical-r2/review-run.json"
    unparseable = [
        (path, entry)
        for entry in [*doc["findings"], *doc["blocks_carried"]]
        if entry.get("cell_reason") in reader.UNPARSEABLE_REASONS
    ]
    unlocated = [(path, entry) for entry in reader.unlocated_blocks(doc)]
    assert len(unlocated) == 3
    assert reader.open_bug_named([path], unparseable, unlocated) == "; ".join([
        f"{path} skills/_lib/ledger_import/importer.py:257 cell_reason=untagged",
        f"{path} -:- (unlocated: waiver only) cell_reason=untagged",
        f"{path} -:- (unlocated: waiver only) cell_reason=untagged",
        f"{path} -:- (unlocated: waiver only)",
    ])


def test_finding_whose_file_has_no_id_is_named_waiver_only(reader):
    """A block whose file carried_id cannot key (it holds whitespace) has no id,
    so it can never settle: it is named `-:- (unlocated: waiver only)`, not by
    its file and line."""
    entry = finding("lib/a b.py", 4, "block")
    assert reader.carried_id(entry) is None
    assert reader.unlocated_blocks({"findings": [entry]}) == [entry]
    assert reader.open_bug_named(["open.json"], [], [("open.json", entry)]) == (
        "open.json -:- (unlocated: waiver only)"
    )


def test_located_finding_agrees_with_carried_id(reader):
    """A finding counted as located is one carried_id keys."""
    entry = finding("lib/a.py", 4, "block")
    assert reader.carried_id(entry) is not None
    assert reader.finding_unlocated(entry) is False


def test_unlocated_finding_of_a_receipt_not_open_is_not_named(reader):
    """Only the open receipts the gate refuses on are read for unlocated findings."""
    entry = finding(None, None, "block")
    assert reader.open_bug_named(["open.json"], [], [("other.json", entry)]) == "open.json"


@pytest.mark.parametrize(
    ("entry", "unlocated"),
    [
        pytest.param({"file": "a.sh", "line": 1}, False, id="located"),
        pytest.param({"file": None, "line": 1}, True, id="file-null"),
        pytest.param({"file": "", "line": 1}, True, id="file-empty"),
        pytest.param({"line": 1}, True, id="file-missing"),
        pytest.param({"file": "a.sh", "line": None}, True, id="line-null"),
        pytest.param({"file": "a.sh"}, True, id="line-missing"),
        pytest.param({"file": "a.sh", "line": 0}, True, id="line-zero"),
        pytest.param({"file": "a.sh", "line": True}, True, id="line-bool"),
        pytest.param({"file": "a.sh", "line": "1"}, True, id="line-string"),
        pytest.param({"file": 3, "line": 1}, True, id="file-not-a-string"),
        pytest.param({"file": "a b.sh", "line": 1}, True, id="file-with-a-space"),
        pytest.param({"file": "a\tb.sh", "line": 1}, True, id="file-with-a-tab"),
        pytest.param({"file": "a.sh\n", "line": 1}, True, id="file-with-a-newline"),
        pytest.param({"file": "a.sh", "line": 1, "description": None}, False, id="located-no-description"),
        pytest.param("a.sh:1", True, id="not-an-object"),
    ],
)
def test_finding_unlocated_fails_closed(reader, entry, unlocated):
    """A locator that cannot be read counts as unlocated."""
    assert reader.finding_unlocated(entry) is unlocated


# CARRY-SETTLE-RECORD1 at the merge gate. A settled sibling,
# `<dir>-settled/review-run.json`, counts in its original's place only after the
# reader re-derives it against its source (review_receipts.settlements); the
# store-level checks are tested in test_review_run.py. Nothing writes a sibling
# yet: these are built as the settle command will write them.

SETTLE_A = finding("lib/p.py", 7, "block", description="the unchecked path")
SETTLE_H = finding("lib/h.py", 5, "harden", description="the cache is read twice")


def settle_carried(entry):
    return {**entry, "residual_root": finding_id(entry), "raised_round": 1}


def settle_record(entry):
    """A probe-run settle record for carried `entry`, raised at OTHER (round 1's head)."""
    return {
        "kind": "probe-run", "prior": finding_id(entry), "root": finding_id(entry), "raised_head": OTHER,
        "touched_hunks": [[[entry["line"], 1], [entry["line"], 2]]],
        "probe": {
            "selector": "test:scripts/tests/test_p.py::test_the_unchecked_path", "method": "reverse-apply",
            "unfixed_tree": "d" * 40, "head_tree": "e" * 40,
            "red": {"exit": 1, "output_sha256": "3" * 64}, "green": {"exit": 0, "output_sha256": "4" * 64},
        },
    }


def settle_round_two(blocks=(), hardened=(), family=GPT, **fields):
    """A blind round 2 receipt at SHA carrying `blocks` and `hardened` from round 1."""
    doc = rubric(family, round=2, carried=[settle_carried(entry) for entry in hardened])
    doc.update({
        "blocks_carried": [settle_carried(entry) for entry in blocks],
        "cells": {"block": len(blocks), "harden": 0, "nit": 0},
        "open_bugs": len(blocks),
        "nits_carried": [],
        "resolved_carried": [],
        "reconcile_base": OTHER,
        "reconcile_diff_sha256": "b" * 64,
        "blind_violated": [],
    })
    for key, value in fields.items():
        if value is DROP:
            doc.pop(key, None)
        else:
            doc[key] = value
    return doc


def settle_sibling(name, source, fixed=(), resolved=(), **changes):
    """`source`'s settled sibling: each entry of `fixed` moved out of blocks_carried
    with its settle record, each of `resolved` copied to resolved_carried with one."""
    doc = json.loads(json.dumps(source))
    moved = [settle_carried(entry) for entry in fixed]
    doc["blocks_carried"] = [entry for entry in source["blocks_carried"] if entry not in moved]
    doc["fixed_by_delta"] = [{**entry, "settle": settle_record(entry)} for entry in moved]
    doc["resolved_carried"] = [
        *source.get("resolved_carried", []),
        *({**settle_carried(entry), "settle": settle_record(entry)} for entry in resolved),
    ]
    doc["cells"] = {**source["cells"], "block": source["cells"]["block"] - len(moved)}
    doc["open_bugs"] = doc["cells"]["block"]
    doc.update({
        "settled_from": {
            "receipt": f"{name}/review-run.json",
            "sha256": hashlib.sha256(json.dumps(source).encode("utf-8")).hexdigest(),
        },
        "settled_by": "seat-7",
        "settle_reason": "the named test went red unfixed and green at head",
        "settled_at": "2026-11-07T12:00:00Z",
    })
    doc.update(changes)
    return doc


def settle_gate(rig, second, sibling=None, *, body="ok", extra=()):
    """Sol round 1 (at OTHER) raised A and H; round 2 (at SHA) and its sibling; Claude approves."""
    rig.write("pr-7-sol-r1/review-run.json", rubric(GPT, [SETTLE_A, SETTLE_H], head=OTHER, round=1))
    rig.write("pr-7-sol-r2/review-run.json", second)
    for name, doc in extra:
        rig.write(name, doc)
    if sibling is not None:
        rig.write("pr-7-sol-r2-settled/review-run.json", sibling)
    rig.write("pr-7-claude-empirical-r1/review-run.json", rubric(CLAUDE))
    rig.set_pr(body=body)
    return merge_verb(rig)


def test_a_settled_carried_block_merges_with_no_waiver(rig):
    """T2 G1: Sol round 2 carried round 1's block A; its settled sibling moved A to
    fixed_by_delta on a probe-run record: the gate reads the sibling (no open BUG)
    and merges with no waiver line."""
    second = settle_round_two([SETTLE_A])
    result = settle_gate(rig, second, settle_sibling("pr-7-sol-r2", second, [SETTLE_A]))
    assert result.returncode == 0, result.stdout


def test_the_same_carried_block_without_a_sibling_needs_a_waiver(rig):
    """T2 G1's negative control: no sibling, the store reads as before: A is an open BUG."""
    result = settle_gate(rig, settle_round_two([SETTLE_A]))
    verb_refused(result, "open_bug_without_waiver")


def test_an_invalid_sibling_refuses_the_merge_by_name(rig):
    """T2 G2: a sibling whose settled_from.sha256 is not its source's bytes refuses
    receipt_settlement_invalid at merge, whatever else holds."""
    second = settle_round_two([SETTLE_A])
    sibling = settle_sibling("pr-7-sol-r2", second, [SETTLE_A])
    sibling["settled_from"]["sha256"] = "0" * 64
    result = settle_gate(rig, second, sibling, body=WAIVER_BODY)
    verb_refused(result, "receipt_settlement_invalid")
    assert f"{(rig.store / 'pr-7-sol-r2-settled').resolve()}/review-run.json digest (" in result.stdout


def test_a_settled_harden_needs_no_hardening_line(rig):
    """T2 G14: round 2 carried harden H; its sibling resolved it with a settle record:
    the gate needs no Hardening line for it. Without the sibling it does."""
    second = settle_round_two(hardened=[SETTLE_H])
    result = settle_gate(rig, second, settle_sibling("pr-7-sol-r2", second, resolved=[SETTLE_H]))
    assert result.returncode == 0, result.stdout


def test_a_carried_harden_without_a_sibling_needs_its_hardening_line(rig):
    """T2 G14's negative control."""
    result = settle_gate(rig, settle_round_two(hardened=[SETTLE_H]))
    verb_refused(result, "harden_without_hardening_line")


def test_the_gate_reads_the_settled_sibling_of_an_adjudicated_round(rig):
    """T2 G16: Sol round 2 was unparseable; a seat adjudicated it (block A still carried,
    one open BUG); the sibling settles A from the adjudication: the gate reads the
    sibling in place of both and merges."""
    original = settle_round_two([SETTLE_A], verdict="unparseable", open_bugs=None)
    original["failure"] = {"reason": "review_run_verdict_unparseable: x", "exit_code": 0,
                           "log_path": "/dev/null", "raw_output_path": "/dev/null"}
    adjudicated = adjudication("pr-7-sol-r2", original, open_bugs=1)
    sibling = settle_sibling("pr-7-sol-r2-adjudicated", adjudicated, [SETTLE_A])
    result = settle_gate(rig, original, sibling, extra=[("pr-7-sol-r2-adjudicated/review-run.json", adjudicated)])
    assert result.returncode == 0, result.stdout


def test_an_adjudication_with_fixed_by_delta_still_refuses(rig):
    """T2 G17: fixed_by_delta reads only on a verified settled sibling; an adjudication
    carrying one refuses receipt_contradictory as today."""
    original = settle_round_two([SETTLE_A], verdict="unparseable", open_bugs=None)
    original["failure"] = {"reason": "review_run_verdict_unparseable: x", "exit_code": 0,
                           "log_path": "/dev/null", "raw_output_path": "/dev/null"}
    adjudicated = adjudication(
        "pr-7-sol-r2", original, blocks_carried=[], cells={"block": 0, "harden": 0, "nit": 0},
        fixed_by_delta=[{**settle_carried(SETTLE_A), "settle": settle_record(SETTLE_A)}],
    )
    result = settle_gate(rig, original, extra=[("pr-7-sol-r2-adjudicated/review-run.json", adjudicated)])
    verb_refused(result, "receipt_contradictory")
    assert "fixed_by_delta lib/p.py:7 (no runner turn clears a carried block)" in result.stdout


def test_a_sol_fallback_sibling_counts_as_its_lane_at_merge(rig):
    """T2 lane namespace through the gate: Sol round 2 ran on the Codex fallback
    (lane codex in `pr-7-sol-r2`); its settled sibling is read as the sol lane's
    round 2 and merges with no waiver."""
    second = settle_round_two([SETTLE_A], family=("codex", CODEX))
    result = settle_gate(rig, second, settle_sibling("pr-7-sol-r2", second, [SETTLE_A]))
    assert result.returncode == 0, result.stdout


def test_a_blind_violation_with_no_sibling_reads_as_today(rig):
    """T2 G29 (negative control): the not_blind check binds a settlement's source only;
    a blind receipt with a recorded violation and no sibling merges as today."""
    second = settle_round_two(blind_violated=["/scratch/pr-7-sol-r1.result.output.md"])
    result = settle_gate(rig, second)
    assert result.returncode == 0, result.stdout


def test_a_sibling_of_a_round_with_a_blind_violation_refuses(rig):
    """T2 G25: a source that recorded a blind violation cannot be settled."""
    second = settle_round_two([SETTLE_A], blind_violated=["/scratch/pr-7-sol-r1.result.output.md"])
    result = settle_gate(rig, second, settle_sibling("pr-7-sol-r2", second, [SETTLE_A]), body=WAIVER_BODY)
    verb_refused(result, "receipt_settlement_invalid")
    assert "review-run.json not_blind (" in result.stdout


def later_settle_store(rig, *, named=SETTLE_A, lane="sol", head=SHA, round_number=4,
                       own=(), shifted=False, invalid=False, source=None, sibling=None, tier=None,
                       carried_round_field=None, carry_head=SHA, round_order=None):
    """Repeated same-head carries, followed by one verified settlement of the lane."""
    families = {"sol": GPT, "claude-empirical": CLAUDE}
    raised = [SETTLE_A, SETTLE_H]
    if named != SETTLE_A:
        raised.append(named)
    for raising_lane, family in families.items():
        rig.write(f"pr-7-{raising_lane}-r1/review-run.json",
                  rubric(family, raised, head=OTHER, round=1, round_order=round_order))
    carry_rounds = (2, 3) if round_number == 4 else (3, 4)
    for carried_round in carry_rounds:
        recorded_round = carried_round if carried_round_field is None else carried_round_field
        doc = settle_round_two([SETTLE_A], [SETTLE_H], round=recorded_round,
                               reviewed_head=carry_head, round_order=round_order)
        if shifted:
            doc["blocks_carried"][0]["line"] += carried_round
            doc["hardened_carried"][0]["line"] += carried_round
        doc["findings"] = list(own)
        for cell in ("block", "harden", "nit"):
            doc["cells"][cell] += sum(entry["cell"] == cell for entry in own)
        doc["open_bugs"] = doc["cells"]["block"]
        if tier is not None:
            doc["tier"] = tier
        rig.write(f"pr-7-sol-r{carried_round}/review-run.json", doc)
    name = f"pr-7-{lane}-r{round_number}"
    if source is None:
        source = settle_round_two([named], [SETTLE_H], family=families[lane],
                                  round=round_number, reviewed_head=head, round_order=round_order)
    if tier is not None:
        source["tier"] = tier
    if sibling is None:
        sibling = settle_sibling(name, source, [named], [SETTLE_H])
    if invalid:
        sibling["settled_from"]["sha256"] = "0" * 64
    rig.write(f"{name}/review-run.json", source)
    if sibling is not False:
        rig.write(f"{name}-settled/review-run.json", sibling)
    if lane == "sol":
        fields = {} if tier is None else {"tier": tier}
        rig.write("pr-7-claude-empirical-r4/review-run.json",
                  rubric(CLAUDE, head=carry_head, round=4, round_order=round_order, **fields))
    rig.set_pr(body="ok")
    return carry_rounds


def unrelated_later_settle(rig, **options):
    """Put the carry rounds at A, then merge only the clean update from main H."""
    repo, approved, head = unrelated_history(rig)
    options.setdefault("head", approved)
    later_settle_store(rig, carry_head=approved, round_order="enforced", **options)
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    return fallback_verbs(rig, sha=head, cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})


@pytest.mark.parametrize("shifted", [False, True], ids=["id", "residual-root"])
def test_unrelated_update_later_settle_clears_earlier_carries(rig, shifted):
    result = unrelated_later_settle(rig, shifted=shifted)
    assert result.returncode == 0, result.stdout
    assert result.stdout.startswith("ok unrelated "), result.stdout


def test_unrelated_update_later_settle_clears_after_the_approved_head(rig):
    """The round/tree gate clears carries on a later reviewed head, not just A."""
    repo, approved, carried_head = unrelated_history(rig)
    head = advance_unrelated_history(repo)
    later_settle_store(rig, carry_head=carried_head, head=carried_head,
                       round_number=5, round_order="enforced")
    rig.write("pr-7-sol-r2/review-run.json",
              rubric(GPT, head=approved, round=2, round_order="enforced"))
    rig.write("pr-7-claude-empirical-r4/review-run.json",
              rubric(CLAUDE, head=approved, round=4, round_order="enforced"))
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    result = fallback_verbs(rig, sha=head, cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})
    assert result.returncode == 0, result.stdout
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(accepted_line(approved, head)), result.stdout


@pytest.mark.parametrize("case", ["other-head", "unfixed-carry", "own-finding"])
def test_unrelated_update_later_settle_keeps_unfixed_blocks(rig, case):
    options = {
        "other-head": {"head": "f" * 40},
        "unfixed-carry": {"named": finding("lib/other.py", 9, "block")},
        "own-finding": {"own": [SETTLE_A]},
    }
    result = unrelated_later_settle(rig, **options[case])
    assert result.returncode == 2, result.stdout
    assert "unrelated_update_refused: a open_bug_without_waiver:" in result.stdout, result.stdout
    assert "pr-7-sol-r2/review-run.json" in result.stdout


@pytest.mark.parametrize("fixed", [True, False], ids=["fixed", "unfixed"])
def test_unrelated_update_later_settle_filters_carried_harden(rig, fixed):
    # Build after A is known, so both source and sibling bind to its exact head.
    repo, approved, head = unrelated_history(rig)
    source = settle_round_two([SETTLE_A], [SETTLE_H], round=4,
                              reviewed_head=approved, round_order="enforced")
    sibling = settle_sibling("pr-7-sol-r4", source, [SETTLE_A],
                             [SETTLE_H] if fixed else [])
    later_settle_store(rig, carry_head=approved, head=approved, round_order="enforced",
                       source=source, sibling=sibling)
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"))
    result = fallback_verbs(rig, sha=head, cwd=repo,
        extra_env={"MERGE_TEST_REPOSITORY": str(rig.dir / "origin.git")})
    if fixed:
        assert result.returncode == 0, result.stdout
        assert_fallback_eligible(result.gate)
    else:
        assert result.returncode == 2, result.stdout
        assert "harden_without_hardening_line:" in result.stdout, result.stdout


def test_unrelated_update_later_settle_never_double_counts(rig, reader):
    later_settle_store(rig, own=[SETTLE_A])
    entry = next(item for item in reader._target_receipts(str(rig.store), 7, URL_REPO)
                 if item["path"].endswith("pr-7-sol-r2/review-run.json"))
    original = json.loads(json.dumps(entry["doc"]))
    for _ in range(2):
        bugs, harden = reader._unrelated_receipt(
            entry, counted=False, required="docs", culprits=[], digest=digest(["notes.md"]),
        )
        assert bugs == 1, "repeated carry clearing erased the receipt's own block"
        assert harden == []
        assert entry["doc"] == original, "carry clearing mutated the raw validation document"


def later_settle_read(rig, command="ready"):
    """Read the fixture with the actual gated reader and its isolated temp roots."""
    _, env = rig.command()
    reader = rig.script.parent / "review_receipts.py"
    if command == "ready":
        argv = [sys.executable, str(reader), "ready", SHA, str(rig.store), "7", "--repo", URL_REPO]
    else:
        code = (
            "import json, runpy, sys; r = runpy.run_path(sys.argv[1]); blocks = []; "
            "current = r['current_receipts'](sys.argv[2], sys.argv[3], 7, "
            "pr_repo='example/repo', open_blocks=blocks); "
            "print(json.dumps({'current': current, 'open_blocks': blocks}))"
        )
        argv = [sys.executable, "-c", code, str(reader), str(rig.store), SHA]
    return subprocess.run(argv, env=env, capture_output=True, text=True)


@pytest.mark.parametrize("shifted", [False, True], ids=["id", "residual-root"])
def test_later_settle_clears_earlier_carries_for_ready_and_merge(rig, shifted):
    later_settle_store(rig, shifted=shifted)
    ready = later_settle_read(rig)
    assert ready.returncode == 0, "later settlement left earlier carries open: " + ready.stdout + ready.stderr
    reading = later_settle_read(rig, "current")
    assert reading.returncode == 0, reading.stderr
    counted = json.loads(reading.stdout)
    assert counted["open_blocks"] == [], "settled earlier carries still require an owner waiver"
    assert all(bugs == 0 and harden == [] for _, _, bugs, harden in counted["current"])
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("case", ["different-entry", "other-lane", "other-head", "earlier-round"])
def test_later_settle_does_not_clear_unmatched_carries(rig, case):
    options = {
        "different-entry": {"named": finding("lib/other.py", 9, "block")},
        "other-lane": {"lane": "claude-empirical"},
        "other-head": {"head": "f" * 40},
        "earlier-round": {"round_number": 2},
    }
    rounds = later_settle_store(rig, **options[case])
    ready = later_settle_read(rig)
    assert ready.returncode == 2, "unmatched settlement cleared READY: " + ready.stdout
    assert "ready_open_bug:" in ready.stdout, ready.stdout
    for carried_round in rounds:
        assert f"pr-7-sol-r{carried_round}/review-run.json family=gpt open_bugs=1" in ready.stdout
    reading = later_settle_read(rig, "current")
    assert reading.returncode == 0, reading.stderr
    counted = json.loads(reading.stdout)
    assert len(counted["open_blocks"]) == 2
    for _, _, bugs, entries in counted["open_blocks"]:
        assert bugs == 1
        assert len(entries) == 1 and entries[0][0] is False
    result = merge_verb(rig)
    verb_refused(result, "open_bug_without_waiver")


def test_later_settle_never_clears_own_findings(rig):
    later_settle_store(rig, own=[SETTLE_A, SETTLE_H])
    ready = later_settle_read(rig)
    assert ready.returncode == 2, ready.stdout
    assert "ready_open_bug:" in ready.stdout, ready.stdout
    reading = later_settle_read(rig, "current")
    assert reading.returncode == 0, reading.stderr
    counted = json.loads(reading.stdout)
    for _, _, bugs, entries in counted["open_blocks"]:
        assert bugs == 1, "settlement must clear only the carried copy"
        assert len(entries) == 1 and entries[0][0] is True
    hardens = [entry for _, _, _, entries in counted["current"] for entry in entries]
    assert len(hardens) == 2 and all(entry["seen_state"] == "own" for entry in hardens)
    verb_refused(merge_verb(rig), "open_bug_without_waiver")
    rig.set_pr(body=WAIVER_BODY)
    verb_refused(merge_verb(rig), "harden_without_hardening_line")


def test_invalid_later_settle_still_refuses_the_store(rig):
    later_settle_store(rig, invalid=True)
    ready = later_settle_read(rig)
    assert ready.returncode == 2, ready.stdout
    assert "receipt_settlement_invalid:" in ready.stdout and "digest (" in ready.stdout
    verb_refused(merge_verb(rig), "receipt_settlement_invalid")


def test_later_settle_keeps_its_own_shared_root_carry_open(rig):
    source = settle_round_two([SETTLE_A, {**SETTLE_A, "line": 8}], [SETTLE_H], round=4)
    source["blocks_carried"][1]["residual_root"] = finding_id(SETTLE_A)
    sibling = settle_sibling("pr-7-sol-r4", source, [SETTLE_A], [SETTLE_H])
    later_settle_store(rig, source=source, sibling=sibling)
    ready = later_settle_read(rig)
    assert ready.returncode == 2, "settle cleared its own shared-root carry: " + ready.stdout
    assert "ready_open_bug:" in ready.stdout
    assert "pr-7-sol-r4-settled/review-run.json family=gpt open_bugs=1" in ready.stdout
    verb_refused(merge_verb(rig), "open_bug_without_waiver")


def test_later_settle_requires_a_verified_sibling_to_clear_carries(rig):
    source = settle_round_two(
        round=4, resolved_carried=[settle_carried(SETTLE_A), settle_carried(SETTLE_H)],
    )
    later_settle_store(rig, source=source, sibling=False)
    reading = later_settle_read(rig, "current")
    assert reading.returncode == 0, reading.stderr
    counted = json.loads(reading.stdout)
    earlier = [entry for entry in counted["current"] if re.search(r"-r[23]/", entry[0])]
    assert len(earlier) == 2
    assert all(bugs == 1 and len(harden) == 1 for _, _, bugs, harden in earlier), \
        "ordinary resolved_carried cleared earlier blocks or hardens"
    ready = later_settle_read(rig)
    assert ready.returncode == 2 and "ready_open_bug:" in ready.stdout, ready.stdout
    verb_refused(merge_verb(rig), "open_bug_without_waiver")


def test_later_settle_matches_the_settled_entry_residual_root(rig):
    source = settle_round_two([SETTLE_A], [SETTLE_H], round=4)
    source["blocks_carried"][0]["line"] = 70
    sibling = settle_sibling("pr-7-sol-r4", source, resolved=[SETTLE_H])
    moved = source["blocks_carried"][0]
    sibling["blocks_carried"] = []
    sibling["fixed_by_delta"] = [{
        **moved, "settle": {**settle_record(moved), "root": finding_id(SETTLE_A)},
    }]
    sibling["cells"]["block"] = sibling["open_bugs"] = 0
    later_settle_store(rig, source=source, sibling=sibling)
    ready = later_settle_read(rig)
    assert ready.returncode == 0, "settled-side residual root left carries open: " + ready.stdout
    reading = later_settle_read(rig, "current")
    assert reading.returncode == 0, reading.stderr
    counted = json.loads(reading.stdout)
    assert counted["open_blocks"] == []
    assert all(bugs == 0 and harden == [] for _, _, bugs, harden in counted["current"])
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


def test_later_settle_does_not_clear_inherited_unverified_resolutions(rig):
    source = settle_round_two(
        [SETTLE_A], round=4, resolved_carried=[settle_carried(SETTLE_H)],
    )
    sibling = settle_sibling("pr-7-sol-r4", source, [SETTLE_A])
    later_settle_store(rig, source=source, sibling=sibling)
    reading = later_settle_read(rig, "current")
    assert reading.returncode == 0, reading.stderr
    earlier = [entry for entry in json.loads(reading.stdout)["current"] if re.search(r"-r[23]/", entry[0])]
    assert len(earlier) == 2
    assert all(bugs == 0 and len(harden) == 1 for _, _, bugs, harden in earlier), \
        "inherited resolution without settle evidence cleared an earlier harden"
    verb_refused(merge_verb(rig), "harden_without_hardening_line")


@pytest.mark.parametrize("mismatched_field", ["settled", "carried"])
def test_later_settle_orders_the_sibling_by_directory_not_document_round(rig, mismatched_field):
    if mismatched_field == "settled":
        source = settle_round_two([SETTLE_A], [SETTLE_H], round=5)
        sibling = settle_sibling("pr-7-sol-r2", source, [SETTLE_A], [SETTLE_H])
        later_settle_store(rig, round_number=2, source=source, sibling=sibling)
        ready = later_settle_read(rig)
        assert ready.returncode == 2, "directory r2 cleared later rounds: " + ready.stdout
        assert "ready_open_bug:" in ready.stdout, ready.stdout
        for carried_round in (3, 4):
            assert f"pr-7-sol-r{carried_round}/review-run.json family=gpt open_bugs=1" in ready.stdout
        verb_refused(merge_verb(rig), "open_bug_without_waiver")
    else:
        later_settle_store(rig, carried_round_field=5)
        ready = later_settle_read(rig)
        assert ready.returncode == 0, "document round hid earlier directory carries: " + ready.stdout
        result = merge_verb(rig)
        assert result.returncode == 0, result.stdout


def test_later_settle_renders_the_cleared_ready_issue_count(rig):
    later_settle_store(rig, tier="guard")
    for name in ("roll_land_required.py", "check-pr-optics.py"):
        shutil.copy2(SCRIPT.parent / name, rig.script.parent / name)
    _, env = rig.command()
    patterns = rig.dir / "public-optics.tsv"
    patterns.write_text("")
    env["PUBLIC_OPTICS_PATTERNS"] = str(patterns)
    render_dir = rig.dir / "render"
    render_dir.mkdir()
    result = subprocess.run(
        [sys.executable, str(rig.script.parent / "review_receipts.py"),
         "ready", SHA, str(rig.store), "7", "--repo", URL_REPO, "--render", str(render_dir)],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rendered = (render_dir / "review.md").read_text()
    for carried_round in (2, 3):
        line = next(line for line in rendered.splitlines() if f"Round {carried_round}; lane sol;" in line)
        assert line.endswith("issues 0."), "READY rendered cleared carries as open issues: " + line


# CARRY-SETTLE-PROBE1 at the merge gate: a sibling as the settle command's writer
# builds it (build_settled_sibling, from the source receipt's exact bytes and a
# RED/GREEN probe object), placed with its index line, merges with no waiver line.


def test_a_sibling_from_the_settle_writer_merges_with_no_waiver(rig):
    import runpy

    namespace = runpy.run_path(str(ROOT / "scripts" / "review"), run_name="review_settle_under_test")
    second = settle_round_two([SETTLE_A])
    text = namespace["build_settled_sibling"](
        ("pr-7-sol-r2/review-run.json", json.dumps(second).encode("utf-8")),
        [{
            "entry": second["blocks_carried"][0], "raised_head": OTHER, "touched_hunks": [[[7, 1], [7, 1]]],
            "kind": "probe-run", "evidence": settle_record(SETTLE_A)["probe"],
        }],
        by="seat-7", reason="the named test went red unfixed and green at head", at="2026-11-07T12:00:00Z",
    )
    assert json.loads(text)["open_bugs"] == 0
    rig.write("pr-7-sol-r1/review-run.json", rubric(GPT, [SETTLE_A, SETTLE_H], head=OTHER, round=1))
    rig.write("pr-7-sol-r2/review-run.json", second)
    rig.write("pr-7-sol-r2-settled/review-run.json", text, raw=True)
    rig.write("pr-7-claude-empirical-r1/review-run.json", rubric(CLAUDE))
    rig.set_pr(body="ok")
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout


# SETTLE-LANE1 at the merge gate: a sibling the settle writer builds from a settle
# turn's lane-probe record, with the lane's raw output archived beside it under
# the store, merges with no Waiver and no Hardening line; without the archived
# output the record does not hold and the gate refuses it by name. A block's
# record names both families' turns (CARRY-SECOND-FAMILY1), each archived.


@pytest.mark.parametrize("archived", [True, False])
def test_a_lane_probe_sibling_from_the_settle_writer_merges_with_no_waiver(rig, archived):
    import runpy

    namespace = runpy.run_path(str(ROOT / "scripts" / "review"), run_name="review_settle_under_test")
    second = settle_round_two([SETTLE_A])
    output = b"the lane's raw output\n"
    other = b"the other family's raw output\n"
    path = "pr-7-sol-r2-settled/settle-%s.raw" % hashlib.sha256(finding_id(SETTLE_A).encode("utf-8")).hexdigest()[:16]
    second_path = path[: -len(".raw")] + ".second.raw"
    command = "python3 -m pytest -q tests/test_p.py::test_the_unchecked_path"
    text = namespace["build_settled_sibling"](
        ("pr-7-sol-r2/review-run.json", json.dumps(second).encode("utf-8")),
        [{
            "entry": second["blocks_carried"][0], "raised_head": OTHER, "touched_hunks": [[[7, 1], [7, 1]]],
            "kind": "lane-probe",
            "evidence": {
                "lane": "sol", "launch_kind": "lane-launch", "served_model": SOL,
                "command": command, "red": 1, "green": 0,
                "output_sha256": hashlib.sha256(output).hexdigest(), "output_path": path,
                "second": {
                    **SETTLE_TURNS["claude-empirical"], "command": command, "red": 1, "green": 0,
                    "output_sha256": hashlib.sha256(other).hexdigest(), "output_path": second_path,
                },
            },
        }],
        by="seat-7", reason="the lane's settle turn ran the test red unfixed and green at head",
        at="2026-11-08T12:00:00Z",
    )
    assert json.loads(text)["open_bugs"] == 0
    rig.write("pr-7-sol-r1/review-run.json", rubric(GPT, [SETTLE_A, SETTLE_H], head=OTHER, round=1))
    rig.write("pr-7-sol-r2/review-run.json", second)
    rig.write("pr-7-sol-r2-settled/review-run.json", text, raw=True)
    if archived:
        rig.write(path, output.decode("utf-8"), raw=True, index=False)
        rig.write(second_path, other.decode("utf-8"), raw=True, index=False)
    rig.write("pr-7-claude-empirical-r1/review-run.json", rubric(CLAUDE))
    rig.set_pr(body="ok")
    result = merge_verb(rig)
    if archived:
        assert result.returncode == 0, result.stdout
    else:
        verb_refused(result, "receipt_settlement_invalid")
        assert "lane_probe (" in result.stdout


# --items: the rows' ledger items, closed without adding links after MERGED.

ROW_ITEM_LOG = "row-item.log"
# A helper that succeeds: row-item.sh's status line, then a footer line.
ROW_ITEM_OK = 'printf "row-item %s %s: written=1 revision=3\nfooter\n" "$1" "$2"'
WHY = f"merged by merge-pr.sh at head {SHA}"
DIGEST = f"merge-pr: merged {URL} head={SHA} squash"
LEDGER_LIB = ROOT / "skills" / "_lib"
LEDGER_CLI = ROOT / "scripts" / "ledger"
ITEM_LINE = re.compile(r"merge-pr: (items: |finding: items_)")


def row_item_stub(rig, body=ROW_ITEM_OK, *, proposal='echo "DECISIONS: reviewed proposal"'):
    """A stand-in scripts/row-item.sh in the rig's copy: it logs its argv as one JSON line, then runs `body`.

    `$DIR` is the rig's directory inside `body`.
    """
    path = rig.script.parent / "row-item.sh"
    log = rig.dir / ROW_ITEM_LOG
    path.write_text(
        "#!/bin/bash\n"
        f"DIR={shlex.quote(str(rig.dir))}\n"
        'if [ "$1" = decisions-show ]; then\n'
        f"{shlex.quote(sys.executable)} -c 'import json, sys; print(json.dumps(sys.argv[1:]))' \"$@\" "
        f">> {shlex.quote(str(log) + '.reads')}\n"
        f"{body if proposal is None else proposal}\n"
        "exit $?\nfi\n"
        f"{shlex.quote(sys.executable)} -c 'import json, sys; print(json.dumps(sys.argv[1:]))' \"$@\" "
        f">> {shlex.quote(str(log))}\n"
        f"{body}\n"
    )
    path.chmod(0o755)
    return path


def row_item_calls(rig, *, reads=False):
    names = [ROW_ITEM_LOG + ".reads", ROW_ITEM_LOG] if reads else [ROW_ITEM_LOG]
    return [json.loads(line) for name in names
            if (rig.dir / name).exists() for line in (rig.dir / name).read_text().splitlines()]


def expected_calls(*ids, harness="merge-pr"):
    calls = []
    for item in ids:
        calls.append(["close", item, "--pr", URL, "--why", WHY, "--harness", harness, "--agent", "merge-pr"])
    return calls


def item_lines(result):
    return [line for line in result.stderr.splitlines() if ITEM_LINE.match(line)]


def fresh_rig(tmp_path, name):
    (tmp_path / name).mkdir()
    return Rig(tmp_path / name)


def test_items_close_each_id_in_order_without_linking_after_the_merge(rig):
    stub_entry(rig)
    row_item_stub(rig)
    result = rig.run(items="A,B")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [DIGEST]
    assert row_item_calls(rig) == expected_calls("A", "B")
    assert item_lines(result) == [
        "merge-pr: items: close A (written=1 revision=3)",
        "merge-pr: items: close B (written=1 revision=3)",
    ]
    # The write comes after the merge: the calls are the run's last stderr lines.
    assert result.stderr.splitlines()[-2:] == item_lines(result)


def test_items_accepts_every_form_of_the_row_id_grammar(rig):
    stub_entry(rig)
    row_item_stub(rig)
    ids = ["LS4a", "x.y:z@w+v-u", "9", "A" * 200]
    result = rig.run(items=",".join(ids))
    assert result.returncode == 0, result.stderr
    assert row_item_calls(rig) == expected_calls(*ids)


def test_items_attribution_is_ledger_harness_else_merge_pr(rig):
    stub_entry(rig)
    row_item_stub(rig)
    result = rig.run(items="A", extra_env={"LEDGER_HARNESS": "seat-h"})
    assert result.returncode == 0, result.stderr
    assert row_item_calls(rig) == expected_calls("A", harness="seat-h")


# (a) The write never changes the exit code or stdout. Each body is what the
# stand-in helper does after logging; None is no row-item.sh at all.
FAILING_HELPERS = {
    "exit-1": ("exit 1", "rc=1"),
    "exit-2": ("exit 2", "rc=2"),
    "exit-3": ("exit 3", "rc=3"),
    "exit-4": ("exit 4", "rc=4"),
    "killed": ("kill -9 $$", "rc=-9"),
    "flood": ("printf 'x%.0s' {1..100000} >&2; exit 2", "rc=2"),
    "unparsed": ("echo surprise; exit 0", "rc=0"),
    "missing": (None, None),
}


@pytest.mark.parametrize("helper", list(FAILING_HELPERS))
def test_a_failed_ledger_write_never_changes_the_exit_code_or_stdout(tmp_path, helper):
    body, rc = FAILING_HELPERS[helper]
    plain = fresh_rig(tmp_path, "plain")
    stub_entry(plain)
    baseline = plain.run()
    rig = fresh_rig(tmp_path, "items")
    stub_entry(rig)
    if body is not None:
        row_item_stub(rig, body)
    if body is None:
        verb_refused(decisions_check(rig, "A,B"), "merge_pr_decisions_guard_failed A")
        return
    result = rig.run(items="A,B")
    assert (result.returncode, result.stdout) == (baseline.returncode, baseline.stdout), result.stderr
    assert (result.returncode, result.stdout.splitlines()) == (0, [DIGEST])
    lines = item_lines(result)
    assert row_item_calls(rig) == expected_calls("A", "B")
    assert len(lines) == 2, result.stderr
    for line, (verb, item) in zip(lines, [("close", "A"), ("close", "B")]):
        assert line.startswith(f"merge-pr: finding: items_write_failed {verb} {item} {rc}: "), line
        assert f"; rerun: row-item.sh {verb} {item} " in line, line
        assert len(line) < 1000, len(line)


# A helper that exits 0 with a valid status but also prints a finding on
# stderr is a failure, and the finding is shown; only the loop-managed status
# may come with stderr.
@pytest.mark.parametrize("status", ["written=1 revision=3", "no-op revision=3"])
def test_a_valid_status_with_stderr_is_a_failure_that_shows_the_finding(rig, status):
    stub_entry(rig)
    row_item_stub(
        rig,
        f'printf "row-item %s %s: {status}\nfooter\n" "$1" "$2"\n'
        'echo "row_item_unexpected injected-finding" >&2',
    )
    result = rig.run(items="A")
    assert (result.returncode, result.stdout.splitlines()) == (0, [DIGEST]), result.stderr
    assert row_item_calls(rig) == expected_calls("A")
    lines = item_lines(result)
    assert len(lines) == 1, result.stderr
    for line, verb in zip(lines, ["close"]):
        assert line.startswith(
            f"merge-pr: finding: items_write_failed {verb} A rc=0: row_item_unexpected injected-finding; "
            f"rerun: row-item.sh {verb} A "
        ), line
    assert "merge-pr: items: " not in result.stderr


# (b) No path that ends without MERGED writes or prints anything for --items,
# and each is byte-identical with and without it.
def _refuse_train(rig):
    rig.both()
    rig.extra_args = ["--train", str(rig.dir / "absent-train.json")]
    return rig.run()


UNMERGED_PATHS = {
    **{name: (setup, 2) for name, (_stage, setup, *_rest) in REFUSAL_PATHS.items()},
    "train": (_refuse_train, 2),
}


def _normal(text, rig):
    for spelling in {os.path.realpath(rig.dir), str(rig.dir)}:
        text = text.replace(spelling, "<rig>")
    return text


@pytest.mark.parametrize("path", list(UNMERGED_PATHS))
def test_no_path_without_merged_writes_or_prints_for_items(tmp_path, path):
    setup, code = UNMERGED_PATHS[path]
    seen = []
    for name, items in (("plain", None), ("items", "A,B")):
        rig = fresh_rig(tmp_path, name)
        rig.items = items
        row_item_stub(rig)
        result = setup(rig)
        assert result.returncode == code, (result.stdout, result.stderr)
        assert not (rig.dir / ROW_ITEM_LOG).exists(), row_item_calls(rig)
        assert "items_" not in result.stderr, result.stderr
        seen.append((result.returncode, _normal(result.stdout, rig), _normal(result.stderr, rig)))
    assert seen[0] == seen[1]


# (c) The 3 s bound is per call, and a timeout kills the helper's whole group.
HANG_ON_CLOSE_A = 'if [ "$1 $2" = "close A" ]; then ( sleep 6; touch "$DIR/late" ) & wait; fi\n' + ROW_ITEM_OK


def test_each_helper_call_is_bounded_and_its_group_killed(rig):
    stub_entry(rig)
    started = time.monotonic()
    assert rig.run(timeout=60).returncode == 0
    baseline = time.monotonic() - started
    row_item_stub(rig, HANG_ON_CLOSE_A)
    started = time.monotonic()
    result = rig.run(items="A,B", timeout=60)
    elapsed = time.monotonic() - started
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [DIGEST]
    lines = item_lines(result)
    assert lines[0].startswith(
        "merge-pr: finding: items_write_timeout close A: row-item close did not finish in 3s; "
        "rerun: row-item.sh close A "
    ), result.stderr
    # Each call has its own bound: B's close still runs.
    assert lines[1:] == [
        "merge-pr: items: close B (written=1 revision=3)",
    ], result.stderr
    assert [call[:2] for call in row_item_calls(rig)] == [
        ["close", "A"], ["close", "B"]
    ]
    # The hang costs the 3 s bound, never the helper's 6 s.
    assert elapsed - baseline < 4.5, (elapsed, baseline)
    # The helper's background child was killed with its group: it never writes.
    time.sleep(4)
    assert not (rig.dir / "late").exists()


# (d) The grammar, checked before any GitHub read.
BAD_ITEMS = [
    ("", "items_element_empty: 1"),
    ("A,", "items_element_empty: 2"),
    (",A", "items_element_empty: 1"),
    ("A,,B", "items_element_empty: 2"),
    ("A,A", "items_id_duplicate: A"),
    ("A,B,A", "items_id_duplicate: A"),
    ("rm-A", "items_id_invalid: rm-A"),
    ("RM-a", "items_id_invalid: RM-a"),
    ("LS4-r2fix", "items_id_invalid: LS4-r2fix"),
    ("LS4-R3CIFIX", "items_id_invalid: LS4-R3CIFIX"),
    ("x-fix-r1", "items_id_invalid: x-fix-r1"),
    ("A-fix-r1-more", "items_id_invalid: A-fix-r1-more"),
    ("-A", "items_id_invalid: -A"),
    ("A B", "items_id_invalid: A B"),
    ("A, B", "items_id_invalid:  B"),
    ("A/B", "items_id_invalid: A/B"),
    ("A" * 201, "items_id_invalid: " + "A" * 201),
]


@pytest.mark.parametrize("value,reason", BAD_ITEMS)
def test_a_malformed_items_value_refuses_before_any_github_read(rig, value, reason):
    rig.both()
    row_item_stub(rig)
    result = rig.run(items=value)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stderr == f"{RECEIPTS_WARNING}merge-pr: refused: {reason}\n"
    assert result.stdout == ""
    assert rig.calls() == []
    assert row_item_calls(rig) == []
    (entry,) = refusal_log(rig)
    assert (entry["stage"], entry["reason"]) == ("arguments", reason)


@pytest.mark.parametrize("extra", [["--items", "A"], ["--items"]])
def test_a_second_or_valueless_items_is_a_usage_error(rig, extra):
    rig.both()
    row_item_stub(rig)
    rig.extra_args = extra
    result = rig.run(items="B" if extra == ["--items", "A"] else None)
    assert result.returncode == 2
    assert result.stderr.startswith("usage: merge-pr.sh "), result.stderr
    assert "--items ID[,ID]" in result.stderr
    assert rig.calls() == [] and row_item_calls(rig) == [] and refusal_log(rig) == []


def items_grammar_program() -> str:
    match = re.search(r"^ITEMS_GRAMMAR_PY='(.*?)'$", SCRIPT.read_text(), re.S | re.M)
    assert match is not None
    return match.group(1)


def load_row_item():
    spec = importlib.util.spec_from_file_location("row_item_for_merge_test", ROOT / "scripts" / "row_item.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


PARITY_CORPUS = [
    "", "A", "a", "9", "LS4", "LS4a", "ls4", "A.B", "A:B", "A@B", "A+B", "A-B", "A_B", ".A", "_A", "-A",
    "+A", "A B", " A", "A ", "A\tB", "A/B", "A#B", "A~B", "Ä", "rm-A", "RM-A", "Rm-x", "rm", "rmA", "rm_A",
    "LS4-r2fix", "LS4-R2FIX", "LS4-r10reviewfix", "LS4-r3cifix", "LS4-r3fixed", "LS4-r2fix.x",
    "LS4-fix-r3", "A-fix-r1-more", "A-FIX-R9", "Afix-r1", "A" * 199, "A" * 200, "A" * 201, "A\nB",
]


def test_the_items_grammar_is_row_item_s_row_id_grammar():
    module = load_row_item()
    program = items_grammar_program()
    for pattern in (module.LABEL_RE, module.ROUND_END_RE, module.ROUND_FIX_RE):
        assert repr(pattern.pattern)[1:-1] in program or pattern.pattern in program, pattern.pattern

    def helper_accepts(value):
        try:
            module.check_row_id("id", value)
        except module.Refusal:
            return False
        return not (module.ROUND_END_RE.search(value) or module.ROUND_FIX_RE.search(value))

    for value in PARITY_CORPUS:
        assert "," not in value
        proc = subprocess.run([sys.executable, "-I", "-c", program, value], capture_output=True, text=True)
        assert (proc.stdout == "ok\n") == helper_accepts(value), (value, proc.stdout, proc.stderr)
        assert (proc.returncode == 0) == (proc.stdout == "ok\n"), (value, proc.returncode, proc.stdout)


# (e) and (h): the real helper, on this test's own ledger.
def link_real_helper(rig):
    for name in ("row-item.sh", "row_item.py", "row_close_key.py"):
        (rig.script.parent / name).symlink_to(ROOT / "scripts" / name)


def ledger_cli(rig, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("LEDGER_")}
    env.update(HOME=str(rig.dir / "home"), LEDGER_HARNESS="fixture")
    proc = subprocess.run(
        [sys.executable, str(LEDGER_CLI), "--json", "--db", str(rig.dir / "ledger.db"), *args],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


def ledger_events(rig, item):
    if str(LEDGER_LIB) not in sys.path:
        sys.path.insert(0, str(LEDGER_LIB))
    from ledger import store  # noqa: PLC0415

    lg = store.open_ledger_readonly(rig.dir / "ledger.db")
    try:
        return lg.events(item_id=item)
    finally:
        lg.close()


def mint_item(rig, item):
    ledger_cli(rig, "new", "--type=ticket", f"--id={item}", f"--title=title {item}")
    ledger_cli(rig, "note", "--idempotency-key", f"row-item:decisions-proposed:{item}:{SHA}",
               item, "DECISIONS: D1: chose A — reversible — example/repo#7")


def manage_item(rig, item):
    if str(LEDGER_LIB) not in sys.path:
        sys.path.insert(0, str(LEDGER_LIB))
    from ledger import loop, store  # noqa: PLC0415

    with store.open_ledger(rig.dir / "ledger.db") as lg:
        loop.manage_item(lg, item, idempotency_key=uuid.uuid4().hex, harness="loop-test")


def item_status(rig, item):
    return ledger_cli(rig, "query", f"--item={item}")["data"]["items"][0]["status"]


def pr_links(rig, item):
    return [e.payload["target"] for e in ledger_events(rig, item)
            if e.kind == "item.linked" and e.payload.get("rel") == "pr"]


def ledger_run(rig, items):
    (rig.dir / "home").mkdir(exist_ok=True)
    return rig.run(items=items, timeout=120, extra_env={"HOME": str(rig.dir / "home")})


def test_two_items_merge_preserves_one_pr_link_and_rerun_writes_nothing(rig):
    stub_entry(rig)
    link_real_helper(rig)
    mint_item(rig, "A")
    mint_item(rig, "LOOP")
    manage_item(rig, "LOOP")
    ledger_cli(rig, "link", "A", "--rel", "pr", "--target", URL)
    result = ledger_run(rig, "A,LOOP")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [DIGEST]
    lines = item_lines(result)
    assert lines[0].startswith("merge-pr: items: close A (written="), result.stderr
    assert lines[1:] == [
        "merge-pr: finding: items_loop_managed close LOOP: row_item_loop_managed LOOP loop-close",
    ], result.stderr
    assert item_status(rig, "A") == "closed"
    assert pr_links(rig, "A") == [URL]
    notes = [e.payload["text"] for e in ledger_events(rig, "A") if e.kind == "item.note"]
    assert f"closed: {WHY}" in notes
    assert item_status(rig, "LOOP") != "closed"
    assert pr_links(rig, "LOOP") == []
    before = len(ledger_events(rig, "A")) + len(ledger_events(rig, "LOOP"))
    again = ledger_run(rig, "A,LOOP")
    assert again.returncode == 0, again.stderr
    assert item_lines(again)[0].startswith("merge-pr: items: close A (no-op "), again.stderr
    assert len(ledger_events(rig, "A")) + len(ledger_events(rig, "LOOP")) == before


def test_items_do_not_link_an_item_that_was_already_closed(rig):
    """A merge cannot introduce a second PR-linked item, even if already closed."""
    stub_entry(rig)
    link_real_helper(rig)
    mint_item(rig, "C")
    env = {key: value for key, value in os.environ.items() if not key.startswith("LEDGER_")}
    env["HOME"] = str(rig.dir / "home")
    (rig.dir / "home").mkdir(exist_ok=True)
    closed = subprocess.run(
        ["bash", str(ROOT / "scripts" / "row-item.sh"), "close", "C", "--why", "x",
         "--harness", "fixture", "--agent", "fixture", "--db", str(rig.dir / "ledger.db")],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert closed.returncode == 0, closed.stderr
    assert pr_links(rig, "C") == []
    result = ledger_run(rig, "C")
    assert result.returncode == 0, result.stderr
    lines = item_lines(result)
    assert lines[0].startswith("merge-pr: items: close C (no-op "), result.stderr
    assert item_status(rig, "C") == "closed"
    assert pr_links(rig, "C") == []
    assert ledger_run(rig, "C").returncode == 0
    assert pr_links(rig, "C") == []


# (f) Without --items, a confirmed merge prints one omission finding, last.


# (g) A ^C to the run's process group during the write: the helper is in its
# own session, the runner ignores SIGINT, and the run still exits 0.
def test_sigint_during_the_write_still_exits_0_with_the_digest(rig):
    stub_entry(rig)
    row_item_stub(rig, HANG_ON_CLOSE_A)
    argv, env = rig.command(items="A")
    process = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               cwd=rig.dir, start_new_session=True)
    deadline = time.monotonic() + 60
    while not (rig.dir / ROW_ITEM_LOG).exists():
        assert process.poll() is None and time.monotonic() < deadline, process.communicate()
        time.sleep(0.05)
    time.sleep(0.3)
    os.killpg(process.pid, signal.SIGINT)
    stdout, stderr = process.communicate(timeout=60)
    assert process.returncode == 0, stderr
    assert stdout.splitlines() == [DIGEST]
    lines = [line for line in stderr.splitlines() if ITEM_LINE.match(line)]
    assert lines[0].startswith("merge-pr: finding: items_write_timeout close A: "), stderr
    assert lines[1:] == [], stderr
    time.sleep(4)
    assert not (rig.dir / "late").exists()


# SETTLE-LANE-AUTO1 at the merge gate: the settle writer records a settle turn's
# `Settle: open` answer in the sibling's settle_open and leaves the entry carried,
# so the gate still demands its waiver (a block) or its Hardening line (a
# harden); the offered block's fixed answer clears it with neither.

SETTLE_LANE_OUTPUT = b"the lane's raw output\n"
SETTLE_SECOND_OUTPUT = b"the other family's raw output\n"
SETTLE_COMMAND = "python3 -m pytest -q tests/test_p.py::test_the_unchecked_path"
# Each review lane's settle turn: its launch kind and a served model of its family.
SETTLE_TURNS = {
    "sol": {"lane": "sol", "launch_kind": "lane-launch", "served_model": SOL},
    "claude-empirical": {
        "lane": "claude-empirical", "launch_kind": "claude-p", "served_model": "claude-sonnet-5-6-20261001",
    },
}


def settle_archive(entry, name="pr-7-sol-r2", suffix=".raw"):
    return "%s-settled/settle-%s%s" % (
        name, hashlib.sha256(finding_id(entry).encode("utf-8")).hexdigest()[:16], suffix,
    )


def settle_lane_sibling(second, fixed=(), opened=(), disagreed=(), *, name="pr-7-sol-r2", raising="sol", both=True):
    """`second`'s sibling as the settle writer builds it: each of `fixed` moved on a
    lane-probe record of the raising lane's turn, a block's naming the other family's
    turn as `second` (with `both` false, the single-lane shape a T3c-era writer left);
    each of `opened` (a carried block or harden) recorded open on the raising lane and
    each of `disagreed` (a carried block) recorded disagree on the other family's lane,
    in settle_open; every archive at its own prior's path."""
    import runpy

    namespace = runpy.run_path(str(ROOT / "scripts" / "review"), run_name="review_settle_under_test")
    other = "claude-empirical" if raising == "sol" else "sol"
    carried = {finding_id(entry): entry for entry in (*second["blocks_carried"], *second["hardened_carried"])}
    blocks = {finding_id(entry) for entry in second["blocks_carried"]}
    digest = hashlib.sha256(SETTLE_LANE_OUTPUT).hexdigest()
    moves = []
    for entry in fixed:
        evidence = {
            **SETTLE_TURNS[raising], "command": SETTLE_COMMAND, "red": 1, "green": 0, "output_sha256": digest,
            "output_path": settle_archive(entry, name),
        }
        if both and finding_id(entry) in blocks:
            evidence["second"] = {
                **SETTLE_TURNS[other], "command": SETTLE_COMMAND, "red": 2, "green": 0,
                "output_sha256": hashlib.sha256(SETTLE_SECOND_OUTPUT).hexdigest(),
                "output_path": settle_archive(entry, name, ".second.raw"),
            }
        moves.append({
            "entry": carried[finding_id(entry)], "raised_head": OTHER, "touched_hunks": [[[7, 1], [7, 1]]],
            "kind": "lane-probe", "evidence": evidence,
        })
    opens = [
        {
            "entry": carried[finding_id(entry)],
            "answer": answer,
            "evidence": {
                **SETTLE_TURNS[lane], "why": "the named test passes without the fix too", "output_sha256": digest,
                "output_path": settle_archive(entry, name),
            },
        }
        for entries, answer, lane in ((opened, "open", raising), (disagreed, "disagree", other))
        for entry in entries
    ]
    return namespace["build_settled_sibling"](
        (f"{name}/review-run.json", json.dumps(second).encode("utf-8")), moves, opens=opens,
        by="seat-7", reason=f"settle offered by review run after lane {raising} round 2 on bbbbbbbbbbbb",
        at="2026-11-08T12:00:00Z",
    )


def settle_lane_gate(rig, second, text, archived, body, *, name="pr-7-sol-r2", raising="sol"):
    """The raising lane's round 1 (at OTHER) raised A and H; its round 2 and the sibling
    `text`, each of `archived`'s outputs in the store; the other lane approves."""
    family, other_family = (GPT, CLAUDE) if raising == "sol" else (CLAUDE, GPT)
    rig.write(f"{name[:-1]}1/review-run.json", rubric(family, [SETTLE_A, SETTLE_H], head=OTHER, round=1))
    rig.write(f"{name}/review-run.json", second)
    rig.write(f"{name}-settled/review-run.json", text, raw=True)
    for entry in archived:
        rig.write(settle_archive(entry, name), SETTLE_LANE_OUTPUT.decode("utf-8"), raw=True, index=False)
        if settle_archive(entry, name, ".second.raw") in text:
            rig.write(
                settle_archive(entry, name, ".second.raw"), SETTLE_SECOND_OUTPUT.decode("utf-8"), raw=True, index=False,
            )
    other_name = "pr-7-claude-empirical-r1" if raising == "sol" else "pr-7-sol-r1"
    rig.write(f"{other_name}/review-run.json", rubric(other_family))
    rig.set_pr(body=body)
    return merge_verb(rig)


@pytest.mark.parametrize(
    ("raising", "name", "family"),
    [
        pytest.param("sol", "pr-7-sol-r2", GPT, id="P2-sol-raised"),
        pytest.param("claude-empirical", "pr-7-claude-empirical-r2", CLAUDE, id="P1-claude-raised"),
    ],
)
def test_an_offered_block_settled_fixed_merges_with_no_waiver(rig, raising, name, family):
    """O11's gate, P1, P2, P25: the block the delta touched, settled fixed by its raising
    lane's turn as the offer names it and by the other family's turn as `second`, merges
    with no Waiver and no Hardening line, whichever family raised it; the sibling has no
    settle_open key."""
    second = settle_round_two([SETTLE_A], family=family)
    second["blocks_carried"][0]["line_moved_from"] = 6
    text = settle_lane_sibling(second, fixed=[SETTLE_A], name=name, raising=raising)
    sibling = json.loads(text)
    assert "settle_open" not in sibling and sibling["open_bugs"] == 0
    probe = sibling["fixed_by_delta"][0]["settle"]["lane_probe"]
    assert (probe["lane"], probe["second"]["lane"]) == (raising, "claude-empirical" if raising == "sol" else "sol")
    result = settle_lane_gate(rig, second, text, [SETTLE_A], "ok", name=name, raising=raising)
    assert result.returncode == 0, result.stdout


def test_a_single_lane_block_record_refuses_at_merge(rig):
    """P13: a block moved on the raising lane's turn alone (the T3c-era record, no
    `second`) does not hold: the gate refuses receipt_settlement_invalid naming
    lane_probe, though its one archive is in place and the record is otherwise whole."""
    second = settle_round_two([SETTLE_A])
    text = settle_lane_sibling(second, fixed=[SETTLE_A], both=False)
    assert "second" not in json.loads(text)["fixed_by_delta"][0]["settle"]["lane_probe"]
    result = settle_lane_gate(rig, second, text, [SETTLE_A], WAIVER_BODY)
    verb_refused(result, "receipt_settlement_invalid")
    assert "lane_probe (lib/p.py:7 lane_probe keys" in result.stdout, result.stdout


def test_a_block_the_other_family_disagreed_on_still_needs_its_waiver(rig):
    """R4, R8: the other family's lane did not answer a proven fix: the sibling records
    the block disagree on that lane and keeps it carried, so the gate refuses the open
    BUG; with a Waiver line for it, it merges."""
    second = settle_round_two([SETTLE_A])
    text = settle_lane_sibling(second, disagreed=[SETTLE_A])
    sibling = json.loads(text)
    assert [(entry["answer"], entry["lane"]) for entry in sibling["settle_open"]] == [("disagree", "claude-empirical")]
    assert (sibling["fixed_by_delta"], sibling["open_bugs"]) == ([], 1)
    result = settle_lane_gate(rig, second, text, [SETTLE_A], "ok")
    verb_refused(result, "open_bug_without_waiver")
    rig.set_pr(body="Summary\nWaiver: lib/p.py:7 — the unchecked path is unreachable from every caller today\n")
    waived = merge_verb(rig)
    assert waived.returncode == 0, waived.stderr


def test_a_block_answered_open_still_needs_its_waiver(rig):
    """S14: the sibling records the block's open answer in settle_open and keeps it
    carried: the gate reads the sibling and refuses the open BUG as before; with a
    Waiver line for it, it merges."""
    second = settle_round_two([SETTLE_A])
    text = settle_lane_sibling(second, opened=[SETTLE_A])
    sibling = json.loads(text)
    assert [entry["prior"] for entry in sibling["settle_open"]] == [finding_id(SETTLE_A)]
    assert (sibling["fixed_by_delta"], sibling["open_bugs"], sibling["cells"]) == ([], 1, second["cells"])
    result = settle_lane_gate(rig, second, text, [SETTLE_A], "ok")
    verb_refused(result, "open_bug_without_waiver")
    rig.set_pr(body="Summary\nWaiver: lib/p.py:7 — the unchecked path is unreachable from every caller today\n")
    waived = merge_verb(rig)
    assert waived.returncode == 0, waived.stderr


def test_a_harden_answered_open_still_needs_its_hardening_line(rig):
    """A fixed block and an open harden in one sibling: the block needs no waiver, the
    harden keeps its Hardening line."""
    second = settle_round_two([SETTLE_A], hardened=[SETTLE_H])
    text = settle_lane_sibling(second, fixed=[SETTLE_A], opened=[SETTLE_H])
    assert [entry["prior"] for entry in json.loads(text)["settle_open"]] == [finding_id(SETTLE_H)]
    result = settle_lane_gate(rig, second, text, [SETTLE_A, SETTLE_H], "ok")
    verb_refused(result, "harden_without_hardening_line")
    assert "lib/h.py:5" in result.stdout and "lib/p.py:7" not in result.stdout


# ---------------------------------------------------------------------------
# Waiver and hardening lines count only in the visible part of the PR
# body: outside fenced code a sure opener began, not indented as code, and
# above the stop line, the first line outside a fence that holds "<" followed
# by an ASCII letter, "/", "!" or "?", or that looks like a fence line but is
# not a sure opener, or that may begin or continue a link reference
# definition (it hides itself and everything after it). waiver_line and
# hardening_lines (review_receipts.py) read through one filter, and each names
# on stderr every line it drops at or below the stop line or as indented code.
# A line a fence hides is dropped quietly.

VISIBLE_WAIVER = "Waiver: scripts/x.py:12 — the path is unreachable from any caller"
VISIBLE_HARDENING = "Hardening: scripts/x.py:12 — EOR64"
VISIBILITY_NOTE_NAMES = {
    "W": "waiver_line_hidden",
    "H": "hardening_line_hidden",
}


def visibility_note(reader_name, kind, number, stop=None):
    """The stderr line a reader writes for a line it drops: at or below the stop
    line ("stop") or indented as code ("indent")."""
    if kind == "indent":
        return (
            f"{VISIBILITY_NOTE_NAMES[reader_name]}: line {number} is indented as code "
            "(a tab, or four or more spaces, before it); it does not count "
            "(start grant, waiver and hardening lines at the left margin)\n"
        )
    return (
        f"{VISIBILITY_NOTE_NAMES[reader_name]}: line {number} is at or below line {stop}, "
        "where reading stops (raw HTML, a fence line that is not a sure opener, or a link "
        "reference definition, outside a fence); it does not count (put grant, waiver and "
        "hardening lines at the top of the body)\n"
    )


def read_visibility(reader_name, body, reader):
    """(whether the body's line counts, the reader's raw result) for one reader."""
    if reader_name == "W":
        # waiver_line returns the whole matched line, so a counting line indented
        # up to three spaces comes back with that indentation.
        result = reader.waiver_line(body)
        return result is not None and result.lstrip(" ") == VISIBLE_WAIVER, result
    if reader_name == "H":
        result = reader.hardening_lines(body)
        return result == [("scripts/x.py", 12)], result


VISIBILITY_LINE = {"W": VISIBLE_WAIVER, "H": VISIBLE_HARDENING}
HIDE = (False, None)
SHOW = (True, None)


def hidden_at(number, stop):
    return (False, ("stop", number, stop))


def indented_at(number):
    return (False, ("indent", number))


def both_readers(expected):
    return {"W": expected, "H": expected}


# (case, body with {L} for the reader's line, {reader: (counts, note)}); note
# is ("stop", line, stop line), ("indent", line) or None for no stderr at all.
VISIBILITY_CASES = [
    # The hiding forms: none counts.
    ("F1-one-line-comment", "<!--\v{L}\v-->",
     both_readers(hidden_at(1, 1))),
    ("F2-multi-line-comment", "Intro\n<!--\n{L}\n-->\nEnd", both_readers(hidden_at(3, 2))),
    ("F2b-comment-opener-mid-line", "Notes: <!--\n{L}\n-->", both_readers(hidden_at(2, 1))),
    ("F3-unclosed-comment", "Intro\n<!--\n{L}", both_readers(hidden_at(3, 2))),
    ("F4-details-block", "<details>\n<summary>s</summary>\n\n{L}\n\n</details>",
     both_readers(hidden_at(4, 1))),
    ("F6-unclosed-details", "<details>\n{L}", both_readers(hidden_at(2, 1))),
    ("F7-backtick-fence", "```\n{L}\n```", both_readers(HIDE)),
    ("F8-tilde-fence", "~~~\n{L}\n~~~", both_readers(HIDE)),
    ("F9-unclosed-fence", "```\n{L}", both_readers(HIDE)),
    ("F10a-fence-opener-in-comment", "<!--\n```\n-->\n{L}",
     both_readers(hidden_at(4, 1))),
    ("N1-processing-instruction-in-details", "<details>\n<?x </details> ?>\n{L}\n</details>",
     both_readers(hidden_at(3, 1))),
    ("N2-template-in-details", "<details>\n<template></details></template>\n{L}\n</details>",
     both_readers(hidden_at(3, 1))),
    ("N9-processing-instruction", "<?php echo 1; ?>\n{L}", both_readers(hidden_at(2, 1))),
    ("N10-stray-end-tag", "</details>\n{L}", both_readers(hidden_at(2, 1))),
    ("T1-end-tag-in-attribute", '<details title="</details>">\n{L}\n</details>',
     both_readers(hidden_at(2, 1))),
    ("N3-br-in-table-cell", "| a | b<br>c |\n|---|---|\n{L}", both_readers(hidden_at(3, 1))),
    ("N4-bare-placeholder", "Pass <ID> to the tool.\n{L}", both_readers(hidden_at(2, 1))),
    ("N5-backticked-placeholder", "Pass `<ID>` to the tool.\n{L}", both_readers(hidden_at(2, 1))),
    ("N11-byte-order-mark-then-html", "﻿<b>x</b>\n{L}", both_readers(hidden_at(2, 1))),
    ("N12-html-in-unclosed-fence", "```html\n<!--\n{L}", both_readers(HIDE)),
    ("N13-vertical-tab-ends-no-stop-line", "x\v<b>\n{L}", both_readers(hidden_at(2, 1))),
    # A fence line after a byte-order mark is not a sure opener, so it stops.
    ("X1-byte-order-mark-then-fence", "﻿```\n{L}\n```",
     both_readers(hidden_at(2, 1))),
    ("X2-crlf-comment", "<!--\r\n{L}\r\n-->", both_readers(hidden_at(2, 1))),
    ("X3-lone-cr-comment", "<!--\r{L}\r-->", both_readers(hidden_at(2, 1))),
    ("X6-shorter-closer", "````\n{L}\n```", both_readers(HIDE)),
    ("X7-closer-of-other-character", "```\n{L}\n~~~", both_readers(HIDE)),
    ("X8-text-after-closer", "```\n{L}\n``` x", both_readers(HIDE)),
    # Lines that still count.
    ("V1-plain", "{L}", both_readers(SHOW)),
    ("V4-after-closed-fence", "```\nx\n```\n{L}", both_readers(SHOW)),
    ("V5-above-the-stop-line", "{L}\n<!--\nnote", both_readers(SHOW)),
    ("N8-above-a-placeholder", "{L}\nPass <ID> to the tool.", both_readers(SHOW)),
    ("V8-no-less-than-sign", "-->\n{L}", both_readers(SHOW)),
    ("N6-less-than-before-digit-or-space", "n<5 and m < 6\n{L}", both_readers(SHOW)),
    ("N7-html-only-in-closed-fence", "```\n<b>x</b>\n```\n{L}", both_readers(SHOW)),
    ("F10b-comment-opener-in-fence", "```\n<!--\n```\n{L}", both_readers(SHOW)),
    ("S1-line-separator", "Notes {L}", both_readers(SHOW)),
    ("S2-next-line", "Notes\x85{L}", both_readers(SHOW)),
    # Bodies that counted before the stop rule and no longer do.
    ("V2-after-closed-comment", "<!-- c -->\n{L}", both_readers(hidden_at(2, 1))),
    ("V3-after-closed-details", "<details>\nx\n</details>\n{L}", both_readers(hidden_at(4, 1))),
    ("V6-on-the-stop-line", "{L} <!-- note -->", {"W": hidden_at(1, 1), "H": HIDE}),
    ("V7-after-comment-and-vertical-tab", "<!-- c -->\v{L}",
     both_readers(hidden_at(1, 1))),
    ("V9-comment-spanning-lines", "a <!-- x\ny --> b\n{L}", both_readers(hidden_at(3, 1))),
    ("T5-after-details-with-attribute", '<details title="x">\ny\n</details>\n{L}',
     both_readers(hidden_at(4, 1))),
    ("T6d-comment-and-details-on-one-line", '<!-- x --><details title="y">z</details>\n{L}',
     both_readers(hidden_at(2, 1))),
    ("G1-comment-below-first-fence", "```\nx\n```\n<!-- c -->\n{L}",
     both_readers(hidden_at(5, 4))),
    ("G1b-backtick-in-info-string", "Example:\n```x`y\n```\n{L}\n```",
     both_readers(hidden_at(4, 2))),
    # A fence-like line that is not a sure opener is itself the stop line, so
    # the next real fence never becomes its closer. R1 and R2 are the two
    # review repro bodies.
    ("R1-backtick-in-info-string-then-comment", "Notes\n```x`y\n<!--\n```\n{L}\n-->\n",
     both_readers(hidden_at(5, 2))),
    ("R2-list-item-fence-then-comment", "Notes\n- item\n  ```\n<!--\n```\n{L}\n-->\n",
     both_readers(hidden_at(6, 3))),
    ("U1-backtick-info-string-opener", "```x`y\n```\n<!--\n{L}",
     both_readers(hidden_at(4, 1))),
    ("U2-list-item-opener", "- item\n  ```\n```\n<!--\n{L}",
     both_readers(hidden_at(5, 2))),
    ("U3-fence-on-list-item-marker-line", "- ```\n  {L}",
     both_readers(hidden_at(2, 1))),
    # The patterns do not match after ">", so nothing counts and nothing is named.
    ("U4-fence-in-block-quote", "> ```\n> {L}", both_readers(HIDE)),
    ("U5-three-space-indented-opener", "   ```\n{L}\n   ```",
     both_readers(hidden_at(2, 1))),
    ("U8-fence-on-ordered-list-marker-line", "1. ```\n   {L}",
     both_readers(hidden_at(2, 1))),
    ("U9-byte-order-mark-fence-not-closed-below", "﻿```\n```\n{L}",
     both_readers(hidden_at(3, 1))),
    ("U10-four-space-fence-like-line", "    ```\n{L}", both_readers(hidden_at(2, 1))),
    ("U12-tab-fence-like-line", "\t```\n```\n{L}",
     both_readers(hidden_at(3, 1))),
    # A tilde fence may hold a backtick in its info string: a sure opener.
    ("U6-tilde-fence-with-backtick-info", "~~~x`y\n{L}\n~~~", both_readers(HIDE)),
    ("U7-sure-opener-with-info-string", "```py\nx\n```\n{L}", both_readers(SHOW)),
    ("U11-above-the-unsure-line", "{L}\n- item\n  ```", both_readers(SHOW)),
    # A line indented as code never counts; indentation hides only that line.
    ("I1-four-spaces", "    {L}", both_readers(indented_at(1))),
    ("I2-tab", "\t{L}", both_readers(indented_at(1))),
    ("I3-three-spaces-still-count", "   {L}", both_readers(SHOW)),
    ("I4-two-spaces-then-tab", "  \t{L}", both_readers(indented_at(1))),
    # The CommonMark line is indented code though the piece is not, and the
    # other way round.
    ("I5-commonmark-line-indented", "    x\v{L}", {"W": indented_at(1), "H": indented_at(1)}),
    ("I6-piece-indented", "x\v    {L}", {"W": indented_at(1), "H": indented_at(1)}),
    ("I7-non-breaking-spaces", "    {L}",
     {"W": indented_at(1), "H": indented_at(1)}),
    # Fails closed: a renderer shows a list continuation, the filter does not.
    ("I8-list-continuation", "- item\n\n    {L}", {"W": indented_at(3), "H": indented_at(3)}),
    # Indented and below the stop line: the stop note wins.
    ("I9-stop-note-wins", "<b>\n    {L}", {"W": hidden_at(2, 1), "H": hidden_at(2, 1)}),
    # A link reference definition renders nothing, a title or a label that runs
    # over several lines included, so a link-reference line is a stop line: it
    # holds "]:", or, after any spaces, tabs and list-item or block-quote
    # markers, it starts with "[" and holds no "]" without a backslash before
    # it. K1 was round 2's pinned known limit; LR1 is the review's repro body.
    ("K1-multi-line-link-reference-title", "[x]: /url '\n{L}\n'", both_readers(hidden_at(2, 1))),
    ("LR1-double-quote-title", 'Notes\n\n[x]: /url "\n{L}\n"\n', both_readers(hidden_at(4, 3))),
    ("LR2-parenthesis-title", "[x]: /url (\n{L}\n)", both_readers(hidden_at(2, 1))),
    ("LR3-colon-mid-line", "Notes [x]: /url\n{L}", both_readers(hidden_at(2, 1))),
    # In a block quote or a list item the marker line is a lazy continuation of
    # the definition's paragraph.
    ("LR4-block-quote-title", '> [x]: /url "\n{L}\n> "', both_readers(hidden_at(2, 1))),
    ("LR5-list-item-title", '- [x]: /url "\n{L}\n  "', both_readers(hidden_at(2, 1))),
    # A label that goes on to the next line: its first line holds no "]:".
    ("LR6-two-line-label", "[x\n{L}\n]: /url", both_readers(hidden_at(2, 1))),
    ("LR7-escaped-close-bracket-in-label", "[x\\]\n{L}\n]: /url", both_readers(hidden_at(2, 1))),
    ("LR8-block-quote-two-line-label", "> [x\n{L}\n> ]: /url", both_readers(hidden_at(2, 1))),
    ("LR9-list-item-two-line-label", "- [x\n{L}\n  ]: /url", both_readers(hidden_at(2, 1))),
    ("LR10-ordered-list-item-two-line-label", "1. [x\n{L}\n   ]: /url",
     both_readers(hidden_at(2, 1))),
    ("LR11-byte-order-mark-two-line-label", "\ufeff[x\n{L}\n]: /url",
     both_readers(hidden_at(2, 1))),
    # Lines that still count: a marker above the definition, and a marker below
    # a task-list item or an inline link (each holds an unescaped "]" and no
    # "]:").
    ("LV1-above-the-definition", '{L}\n\n[x]: /url "\nnote\n"', both_readers(SHOW)),
    ("LV2-below-task-list-items", "- [ ] item\n- [x] done\n\n{L}", both_readers(SHOW)),
    ("LV3-below-an-inline-link", "See [the notes](https://example.com/x) first.\n{L}",
     both_readers(SHOW)),
    ("LV4-below-a-line-led-by-an-inline-link", "[the notes](https://example.com/x) first.\n{L}",
     both_readers(SHOW)),
]


@pytest.mark.parametrize(
    "body,reader_name,expected",
    [
        pytest.param(template.replace("{L}", VISIBILITY_LINE[name]), name, expected[name],
                     id=f"{case}-{name}")
        for case, template, expected in VISIBILITY_CASES
        for name in ("W", "H")
    ],
)
def test_a_line_counts_only_in_the_visible_part_of_the_body(
    reader, capsys, body, reader_name, expected
):
    capsys.readouterr()
    counts, result = read_visibility(reader_name, body, reader)
    want_counts, note = expected
    assert counts is want_counts, result
    stderr = capsys.readouterr().err
    assert stderr == ("" if note is None else visibility_note(reader_name, *note))


@pytest.mark.parametrize("body", [None, b"Waiver: scripts/x.py:12 - x", 123])
def test_a_body_that_is_not_text_has_no_visible_line(reader, capsys, body):
    capsys.readouterr()
    assert reader.waiver_line(body) is None
    assert reader.hardening_lines(body) == []
    assert reader.visible_lines(body) == []
    assert reader.visible_line_flags(body) == []
    assert reader.raw_html_stop(body) is None
    assert reader.hidden_spans(body) == []
    assert capsys.readouterr().err == ""


LINE_SEPARATORS = ["\n", "\r\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", " ", " "]


def test_visible_lines_are_the_splitlines_pieces_of_a_body_without_html_or_fences(reader):
    """With no fence and no "<", the filter keeps every str.splitlines() piece, unchanged."""
    bodies = [
        "x" + first + VISIBLE_WAIVER + second + "y" + first + second + "z" + second
        for first in LINE_SEPARATORS
        for second in LINE_SEPARATORS
    ]
    assert len(bodies) == 121
    assert [body for body in bodies if reader.visible_lines(body) != body.splitlines()] == []


def test_the_first_visible_waiver_line_wins_and_each_dropped_one_is_named(reader, capsys):
    """waiver_line reads every line: it returns the first one that counts, and after
    the scan names each one it dropped, in body order."""
    capsys.readouterr()
    body = f"{VISIBLE_WAIVER}\n<b>\n{VISIBLE_WAIVER}"
    assert reader.waiver_line(body) == VISIBLE_WAIVER
    assert capsys.readouterr().err == visibility_note("W", "stop", 3, 2)
    body = f"    {VISIBLE_WAIVER}\n{VISIBLE_WAIVER}\n<b>\n{VISIBLE_WAIVER}"
    assert reader.waiver_line(body) == VISIBLE_WAIVER
    assert capsys.readouterr().err == (
        visibility_note("W", "indent", 1) + visibility_note("W", "stop", 4, 3)
    )


def test_the_stop_line_is_its_commonmark_line_number(reader):
    assert reader.raw_html_stop("a\r\nb\rc\n<!-- d -->\ne") == 4
    assert reader.raw_html_stop("```\n<b>\n```\nn<5") is None
    assert reader.visible_line_flags("a\n```\n<b>\n```\nb\n<i>\nc") == [
        True, False, False, False, True, False, False,
    ]


def open_bug_receipts(rig):
    rig.write("claude/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    rig.write("sol/review-run.json", receipt("sol", "gpt-5.6-sol", bugs=1, verdict="changes_requested"))


def test_a_waiver_line_below_raw_html_does_not_lift_an_open_bug(rig):
    rig.set_pr(body=f"Pass <ID> here.\n{VISIBLE_WAIVER}")
    open_bug_receipts(rig)
    result = merge_verb(rig)
    verb_refused(result, "open_bug_without_waiver")
    assert visibility_note("W", "stop", 2, 1) in result.stderr


# The two review repro bodies: a fence line that is not a sure opener, then a
# comment opener, a real fence and the marker line.
UNSURE_FENCE_BODIES = [
    pytest.param("Notes\n```x`y\n<!--\n```\n{L}\n-->\n", (5, 2), id="backtick-in-info-string"),
    pytest.param("Notes\n- item\n  ```\n<!--\n```\n{L}\n-->\n", (6, 3), id="fence-in-list-item"),
]


@pytest.mark.parametrize("body,note", UNSURE_FENCE_BODIES)
def test_a_waiver_line_behind_an_unsure_fence_line_does_not_lift_an_open_bug(rig, body, note):
    rig.set_pr(body=body.replace("{L}", VISIBLE_WAIVER))
    open_bug_receipts(rig)
    result = merge_verb(rig)
    verb_refused(result, "open_bug_without_waiver")
    assert visibility_note("W", "stop", *note) in result.stderr


def test_a_waiver_line_indented_as_code_does_not_lift_an_open_bug(rig):
    rig.set_pr(body=f"Notes\n\n    {VISIBLE_WAIVER}")
    open_bug_receipts(rig)
    result = merge_verb(rig)
    verb_refused(result, "open_bug_without_waiver")
    assert visibility_note("W", "indent", 3) in result.stderr


@pytest.mark.parametrize("body,note", UNSURE_FENCE_BODIES)
def test_a_hardening_line_behind_an_unsure_fence_line_does_not_count(rig, body, note):
    result = gate(
        rig, rubric(GPT, [finding("scripts/x.py", 12, "harden")]),
        body=body.replace("{L}", VISIBLE_HARDENING),
    )
    verb_refused(result, "harden_without_hardening_line")
    assert visibility_note("H", "stop", *note) in result.stderr


def test_a_hardening_line_indented_as_code_does_not_count(rig):
    result = gate(
        rig, rubric(GPT, [finding("scripts/x.py", 12, "harden")]), body=f"\t{VISIBLE_HARDENING}",
    )
    verb_refused(result, "harden_without_hardening_line")
    assert visibility_note("H", "indent", 1) in result.stderr


# The review's repro body: the marker line sits in the double-quoted title of a
# link reference definition, which renders nothing.
LINK_REFERENCE_REPRO = 'Notes\n\n[x]: /url "\n{L}\n"\n'


def test_a_waiver_line_in_a_link_reference_title_does_not_lift_an_open_bug(rig):
    rig.set_pr(body=LINK_REFERENCE_REPRO.replace("{L}", VISIBLE_WAIVER))
    open_bug_receipts(rig)
    result = merge_verb(rig)
    verb_refused(result, "open_bug_without_waiver")
    assert visibility_note("W", "stop", 4, 3) in result.stderr


def test_a_hardening_line_in_a_link_reference_title_does_not_count(rig):
    result = gate(
        rig, rubric(GPT, [finding("scripts/x.py", 12, "harden")]),
        body=LINK_REFERENCE_REPRO.replace("{L}", VISIBLE_HARDENING),
    )
    verb_refused(result, "harden_without_hardening_line")
    assert visibility_note("H", "stop", 4, 3) in result.stderr


def test_a_waiver_line_above_a_link_reference_definition_still_lifts_an_open_bug(rig):
    rig.set_pr(body=f'{VISIBLE_WAIVER}\n\n[x]: /url "\nnote\n"\n')
    open_bug_receipts(rig)
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout
    assert "waiver_line_hidden" not in result.stderr


def test_a_waiver_line_above_raw_html_still_lifts_an_open_bug(rig):
    rig.set_pr(body=f"{VISIBLE_WAIVER}\nPass <ID> here.")
    open_bug_receipts(rig)
    result = merge_verb(rig)
    assert result.returncode == 0, result.stdout
    assert "waiver_line_hidden" not in result.stderr


def test_a_hardening_line_in_a_details_block_does_not_count(rig):
    result = gate(
        rig, rubric(GPT, [finding("scripts/x.py", 12, "harden")]),
        body=f"<details>\n{VISIBLE_HARDENING}\n</details>",
    )
    verb_refused(result, "harden_without_hardening_line")
    assert visibility_note("H", "stop", 2, 1) in result.stderr


def test_a_hardening_line_below_raw_html_leaves_its_finding_unhardened(rig):
    """Two findings at one locator need two lines; the one below the stop line is named."""
    findings = [
        finding("scripts/x.py", 12, "harden", description="first finding at x"),
        finding("scripts/x.py", 12, "harden", description="second finding at x"),
    ]
    result = gate(
        rig, rubric(GPT, findings), body=f"{VISIBLE_HARDENING}\n<b>\n{VISIBLE_HARDENING}",
    )
    verb_refused(result, "harden_without_hardening_line")
    assert visibility_note("H", "stop", 3, 2) in result.stderr


def test_a_hidden_hardening_line_naming_the_pull_request_still_refuses(rig):
    """refuse_self_hardening reads the whole body, so hiding the line fails closed."""
    line = "Hardening: scripts/x.py:12 — #7"
    result = gate(rig, rubric(GPT, [finding("scripts/x.py", 12, "harden")]), body=f"<b>\n{line}")
    verb_refused(result, f"harden_self_referential_ticket: {line} (the ticket is this pull request")


# SKILLS-UNCHECKED-MERGE1: the direct path (the final gate's plain ok, without
# --train) merges only a head with a green pull_request run bound to this pull
# request by its trigger fields, on a head branch no other pull request
# shares; since CI-ONE-RUN-PER-HEAD1 (owner decision 2026-11-23) the run
# certifies whenever it was created. Every refusal is one line, stage `ci`.

CI_WORKFLOW = (
    "name: CI\non: [pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
    "    steps: [{run: 'true'}]\n"
)


def unchecked(result, rig, reason):
    """The run check refused with exactly `reason`."""
    assert (result.returncode, result.stdout) == (1, reason + "\n"), (result.stdout, result.stderr)


def ci_head(rig, files=None):
    """A head whose own workflow, CI, every pull request selects, with both receipts on it.

    The run stub names its run CI at that workflow's path.
    """
    head = fixed_head_repository(
        rig.dir / "ci-origin",
        files if files is not None else {".github/workflows/ci.yml": CI_WORKFLOW, "notes.md": "notes\n"},
    )
    rig.set_pr(head=head)
    rig.write("claude/review-run.json", receipt("claude-empirical", SONNET, head=head))
    rig.write("sol/review-run.json", receipt("sol", SOL, head=head))
    return head


def run_ci_head(rig, head, **env):
    return runs_check(rig, sha=head, extra_env={
        "MERGE_TEST_REPOSITORY": str(rig.dir / "ci-origin"),
        "GH_RUN_PATH": ".github/workflows/ci.yml", "GH_RUN_NAME": "CI", **env,
    })


def uniqueness_reads(rig):
    return [call for call in rig.calls() if call[:1] == ["api"] and any(
        re.match(r"repos/example/repo/pulls\?", arg) for arg in call)]


# (vii) A green pull_request run bound by its trigger fields, and no other
# pull request on its branch: the head merges.
def test_a_head_with_its_own_green_pull_request_run_merges(rig):
    head = ci_head(rig)
    result = run_ci_head(rig, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    # The head was fetched by exact OID, and the head branch read once, encoded.
    assert [call for call in rig.git_fetches() if f"+{head}:refs/merge-pr-proof/head" in call]
    assert [call[-1] for call in uniqueness_reads(rig)] == [
        "repos/example/repo/pulls?head=example%3Aroll%2Ffixture&state=all&per_page=100"
    ]


# (i) A required job skipped: every job of a workflow outside the long-suite
# list is required, so a skipped one refuses by name.
def test_a_skipped_required_job_refuses_unchecked_head(rig):
    rig.both()
    result = runs_check(rig, extra_env={"CI_JOB_CONCLUSION": "skipped"})
    unchecked(result, rig, "run 101 (Fixture) job test conclusion=skipped")


# (ii) The only run was created before READY: the draft-time run. It is green
# and bound, so it certifies the head (A1: when a run was created plays no part).
def test_a_run_created_before_ready_certifies_the_head(rig):
    rig.both()
    result = runs_check(rig, extra_env={"GH_RUN_CREATED_AT": "2026-10-25T09:59:00Z"})
    verb_ok(result)
    assert ready_reads(rig) == []


def test_a_draft_skipped_run_before_ready_is_the_only_run_and_refuses(rig):
    """skills#93-#95's shape: the one pull_request run is the draft-time one, its job skipped.

    A cheap-tier run alone never certifies: it refuses by its skipped job.
    """
    rig.both()
    result = runs_check(rig, extra_env={"GH_RUN_CREATED_AT": "2026-10-25T09:30:00Z", "CI_JOB_CONCLUSION": "skipped"})
    unchecked(result, rig, "run 101 (Fixture) job test conclusion=skipped")


# (iii) The only run of the expected workflow is a push run: green, after
# READY, on the head, but not a pull request's.
def test_a_push_run_of_the_expected_workflow_refuses_unchecked_head(rig):
    head = ci_head(rig)
    result = run_ci_head(rig, head, GH_RUN_EVENT="push")
    unchecked(result, rig, "run 101 (CI) event=push not pull_request")


# (iv) The only run is another head branch's, or another repository's.
@pytest.mark.parametrize("env,shown", [
    ({"GH_RUN_BRANCH": "roll/other"}, "roll/other@example/repo"),
    ({"GH_RUN_HEAD_REPO": "fork/repo"}, "roll/fixture@fork/repo"),
])
def test_a_run_of_another_head_refuses_unchecked_head(rig, env, shown):
    head = ci_head(rig)
    result = run_ci_head(rig, head, **env)
    unchecked(result, rig, f"run 101 (CI) head {shown} is not this pull request's")


def test_a_run_in_another_repository_refuses_unchecked_head(rig):
    head = ci_head(rig)
    result = run_ci_head(rig, head, GH_RUN_REPO="other/repo")
    unchecked(result, rig, "run 101 (CI) repository other/repo is not example/repo")


# (vi) Another pull request on the same head branch (another base), open or
# closed at or after the oldest bound run on the head was created (10:01 here),
# refuses; one closed before it does not.
def sibling(number=8, state="open", closed_at=None, ref="roll/fixture"):
    return {"number": number, "state": state, "closed_at": closed_at, "base": {"ref": "release"},
            "head": {"ref": ref, "repo": {"full_name": "example/repo"}}}


@pytest.mark.parametrize("pull,reason", [
    (sibling(), "pull request #8 also open on head branch roll/fixture"),
    (sibling(state="closed", closed_at="2026-10-25T10:05:00Z"),
     "pull request #8 on head branch roll/fixture closed at or after the oldest run on its head "
     "(2026-10-25T10:05:00Z)"),
])
def test_another_pull_request_on_the_head_branch_refuses_unchecked_head(rig, pull, reason):
    rig.both()
    (rig.dir / "pulls.json").write_text(json.dumps([pull]))
    unchecked(runs_check(rig), rig, reason)


def test_a_pull_request_closed_before_the_oldest_run_on_the_head_branch_does_not_refuse(rig):
    rig.both()
    (rig.dir / "pulls.json").write_text(json.dumps([sibling(state="closed", closed_at="2026-10-25T09:30:00Z")]))
    verb_ok(runs_check(rig))


# R4-1: the head value is percent-encoded whole, so a branch whose name holds
# `&state=open` is the branch GitHub is asked about, and its sibling is found.
def test_the_head_branch_query_encodes_the_whole_head_value(rig):
    rig.both()
    branch = "feat&state=open"
    (rig.dir / "identity.json").write_text(json.dumps({"data": {"repository": {"pullRequest": {
        "headRefName": branch, "labels": {"totalCount": 0, "nodes": []},
        "headRepository": {"nameWithOwner": "example/repo"}, "headRefOid": SHA,
    }}}}))
    (rig.dir / "pulls.json").write_text(json.dumps([sibling(ref=branch)]))
    unchecked(runs_check(rig), rig, f"pull request #8 also open on head branch {branch}")
    assert [call[-1] for call in uniqueness_reads(rig)] == [
        "repos/example/repo/pulls?head=example%3Afeat%26state%3Dopen&state=all&per_page=100"
    ]


def test_a_head_branch_list_without_this_pull_request_refuses_unchecked_head(rig):
    """The list must name this pull request on its branch, or the query read another branch."""
    rig.both()
    unchecked(
        runs_check(rig, extra_env={"GH_PULLS_NO_SELF": "1"}), rig,
        "pull request list for head example:roll/fixture does not list #7",
    )


# R4-2: the head branch and repository pinned with read 1 are read again just
# before the run check; a rename or a move between the reads refuses.
@pytest.mark.parametrize("change,reason", [
    ({"headRefName": "roll/renamed"}, "head branch moved: headRefName roll/fixture -> roll/renamed"),
    ({"headRepository": {"nameWithOwner": "example/moved"}},
     "head repository moved: headRepository example/repo -> example/moved"),
    ({"headRefOid": OTHER}, f"the identity re-read names head {OTHER}, not {SHA}"),
])
def test_an_identity_change_between_the_reads_refuses_unchecked_head(rig, change, reason):
    rig.both()
    pull = {"headRefName": "roll/fixture", "labels": {"totalCount": 0, "nodes": []},
            "headRepository": {"nameWithOwner": "example/repo"}, "headRefOid": SHA}
    (rig.dir / "identity.json").write_text(json.dumps({"data": {"repository": {"pullRequest": pull}}}))
    (rig.dir / "identity2.json").write_text(
        json.dumps({"data": {"repository": {"pullRequest": {**pull, **change}}}})
    )
    unchecked(runs_check(rig), rig, reason)


def test_a_fork_head_refuses_unchecked_head(rig):
    rig.both()
    (rig.dir / "identity.json").write_text(json.dumps({"data": {"repository": {"pullRequest": {
        "headRefName": "roll/fixture", "labels": {"totalCount": 0, "nodes": []},
        "headRepository": {"nameWithOwner": "fork/repo"}, "headRefOid": SHA,
    }}}}))
    unchecked(runs_check(rig), rig, "head repository fork/repo is not the base repository example/repo")


def test_a_head_with_no_workflow_file_refuses_unchecked_head(rig):
    head = ci_head(rig, files={"notes.md": "notes\n"})
    unchecked(run_ci_head(rig, head), rig, f"no workflow file at {head}")


def test_no_run_at_all_refuses_unchecked_head(rig):
    rig.both()
    unchecked(runs_check(rig, extra_env={"GH_NO_RUNS": "1"}), rig, f"no workflow run on {SHA}")


def test_a_failed_run_refuses_unchecked_head_naming_it(rig):
    rig.both()
    unchecked(runs_check(rig, extra_env={"GH_TWO_RUNS": "1"}), rig, "run 102 (Fixture) status=completed conclusion=failure")


# Fail closed: any read the check cannot make refuses, and nothing merges.
@pytest.mark.parametrize("env,detail", [
    ({"GH_RUNS_STATUS": "1"}, "/actions/runs?head_sha="),
    ({"GH_PULLS_STATUS": "1"}, "/pulls?head="),
    ({"GH_JOBS_STATUS": "1"}, "/jobs?"),
])
def test_a_failed_read_refuses_unchecked_head(rig, env, detail):
    rig.both()
    result = runs_check(rig, extra_env=env)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert detail in result.stdout, result.stdout


def test_the_direct_path_makes_no_timeline_read_a_failure_could_refuse(rig):
    """The run check reads no READY (CI-ONE-RUN-PER-HEAD1): a timeline that would fail is never read."""
    rig.both()
    verb_ok(runs_check(rig, extra_env={"GH_TIMELINE_STATUS": "1"}))
    assert ready_reads(rig) == []


def test_the_unrelated_fallback_never_reads_the_head_branch(rig):
    """The run check is the direct path's only: the fallback proves (e)."""
    repo, approved, head = unrelated_history(rig)
    result = unrelated_after_update(rig, repo, approved, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert uniqueness_reads(rig) == []


# The EXIT trap's train-halted line: a SIGTERM while gh pr merge runs sends
# the run through the trap, whose line must not end the cleanup when stderr is
# closed. Both runs leave no temp file and end by the same SIGTERM.


# A read that fails with multi-line error text still refuses on one line.
def test_a_multi_line_read_failure_refuses_unchecked_head_on_one_line(rig):
    rig.both()
    result = runs_check(rig, extra_env={"GH_RUNS_STATUS": "1", "GH_RUNS_STDERR": "gh: HTTP 502\r\nretry later\n"})
    assert result.returncode == 1, (result.stdout, result.stderr)
    lines = result.stdout.split("\n")
    assert len(lines) == 2 and lines[1] == "", result.stdout
    assert lines[0].endswith("gh: HTTP 502 retry later"), lines
    assert "\r" not in result.stdout


def test_a_folded_in_line_is_still_no_hardening_line(rig):
    """The reader accepts no new grammar: a folded-in note refuses."""
    result = gate(
        rig, rubric(GPT, [finding("a.sh", 1, "harden")]),
        body="Design hardening: a.sh:1 — folded in 0123abc\n",
    )
    verb_refused(result, "harden_without_hardening_line")


# TRAIN-CANCELLED-DUP-RUN: a cancelled post-READY run that a later success of
# the same workflow path on the head supersedes (a re-fire's concurrency group
# cancelled it) is named on stderr and not judged, only under a head-branch
# binding the caller proves is this pull request's alone; both runs are
# pull_request runs of that branch in this repository, the cancelled run is its
# first attempt and the success was created while it was alive. Any other
# cancelled run, and every failure, still refuses.

CI_YML = ".github/workflows/ci.yml"
SKILLS_YML = ".github/workflows/skills-ci.yml"
RUN_NAMES = {CI_YML: "CI", SKILLS_YML: "Skills CI"}
# The binding merge-pr's direct path passes: the head branch the identity read
# names, in this repository.
BIND = ("roll/fixture", URL_REPO)


def later(created, seconds):
    """`created` plus `seconds`, in GitHub's form, or None when `created` is not a timestamp."""
    if not isinstance(created, str):
        return None
    try:
        moment = datetime.datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return (moment + datetime.timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_fields(run_id, path, created, status, conclusion, head):
    """A run as GitHub lists it: a first-attempt pull_request run of this pull request's
    branch in this repository, last updated 90 seconds after it was created, its
    pull_requests list naming this pull request."""
    return {
        "id": run_id, "name": RUN_NAMES.get(path, "Fixture"), "path": path, "head_sha": head,
        "created_at": created, "updated_at": later(created, 90), "run_attempt": 1,
        "status": status, "conclusion": conclusion,
        "event": "pull_request", "head_branch": "roll/fixture",
        "head_repository": {"full_name": URL_REPO}, "repository": {"full_name": URL_REPO},
        "pull_requests": [{"number": 7}],
    }


def served_runs(rig, head, runs):
    """The run list the stub serves, as written: (id, path, created, status, conclusion[, change]) each.

    Each run is run_fields' on `head`; a sixth item, a dict, changes any field.
    """
    listed = []
    for entry in runs:
        doc = run_fields(*entry[:5], head)
        doc.update(entry[5] if len(entry) > 5 else {})
        listed.append(doc)
    (rig.dir / "runs.json").write_text(json.dumps(listed))


def superseded_line(run_id, by, path, head):
    return f"superseded: workflow run {run_id} (cancelled) is not judged: run {by}, a later success of {path} on {head}, supersedes it"


def unproved_line(problem, branch="roll/fixture"):
    return f"supersession unproved: head branch {branch}: {problem}; every cancelled run is judged"


# #1405's shape, re-cut so the runs overlap: CI run 101 created 10:01:00 and
# cancelled at 10:02:20 (its last update); CI run 102 created 10:02:00 by the
# ci:full label's re-fire, while 101 was alive.
SHAPE_1405 = [
    (103, SKILLS_YML, "2026-10-25T10:03:00Z", "completed", "success"),
    (102, CI_YML, "2026-10-25T10:02:00Z", "completed", "success"),
    (101, CI_YML, "2026-10-25T10:01:00Z", "completed", "cancelled", {"updated_at": "2026-10-25T10:02:20Z"}),
]


def shape_1405(change_cancelled=None, change_success=None):
    shape = [list(entry) for entry in SHAPE_1405]
    shape[2][5] = {**shape[2][5], **(change_cancelled or {})}
    shape[1].append(dict(change_success or {}))
    return [tuple(entry) for entry in shape]


def test_a_cancelled_run_a_later_same_path_success_supersedes_merges_on_the_direct_path_unchecked_head(rig):
    """#1405's shape: ci:full's re-fire cancelled the older CI run; the newer one and Skills CI are green."""
    head = ci_head(rig)
    served_runs(rig, head, SHAPE_1405)
    result = run_ci_head(rig, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert superseded_line(101, 102, CI_YML, head) in result.stderr.splitlines(), result.stdout


@pytest.mark.parametrize("pull,problem", [
    # P2: the Sol r2 probe: another pull request open on the same branch.
    (sibling(number=91), "pull request #91 also open on head branch roll/fixture"),
    # P3: another pull request on the branch closed after the oldest run (10:01).
    (sibling(number=91, state="closed", closed_at="2026-10-25T10:05:00Z"),
     "pull request #91 on head branch roll/fixture closed at or after the oldest run on its head "
     "(2026-10-25T10:05:00Z)"),
], ids=["p2-another-open", "p3-closed-after-the-oldest-run"])
def test_a_cancelled_run_on_a_branch_another_pull_request_shares_is_judged_unchecked_head(rig, pull, problem):
    """The binding is unproved, so nothing is superseded and the cancelled run refuses."""
    head = ci_head(rig)
    served_runs(rig, head, SHAPE_1405)
    (rig.dir / "pulls.json").write_text(json.dumps([pull]))
    result = run_ci_head(rig, head)
    unchecked(result, rig, "run 101 (CI) status=completed conclusion=cancelled")
    assert "superseded:" not in result.stderr
    assert unproved_line(problem) in result.stderr.splitlines(), result.stdout


def test_a_sibling_closed_in_the_oldest_runs_second_leaves_the_cancelled_run_judged_unchecked_head(rig):
    """A sibling pull request closed at the oldest run's own timestamp may have been open when it started.

    Equality is ambiguous, so the binding is unproved: a later same-branch
    success attributed to that sibling supersedes nothing, and this pull
    request's cancelled run refuses.
    """
    head = ci_head(rig)
    served_runs(rig, head, shape_1405({}, {"pull_requests": [{"number": 91}]}))
    (rig.dir / "pulls.json").write_text(json.dumps([sibling(number=91, state="closed", closed_at="2026-10-25T10:01:00Z")]))
    result = run_ci_head(rig, head)
    unchecked(result, rig, "run 101 (CI) status=completed conclusion=cancelled")
    assert "superseded:" not in result.stderr
    problem = ("pull request #91 on head branch roll/fixture closed at or after the oldest run on its head "
               "(2026-10-25T10:01:00Z)")
    assert unproved_line(problem) in result.stderr.splitlines(), result.stdout


@pytest.mark.parametrize("change_cancelled,change_success", [
    ({"run_attempt": 2}, {}),
    ({"updated_at": "2026-10-25T10:01:50Z"}, {}),
    # Created in the cancelled run's second with a lower id: created before it.
    ({}, {"created_at": "2026-10-25T10:01:00Z", "id": 100}),
], ids=["p6-cancelled-attempt-2", "p7-success-after-the-cancelled-run-ended", "p7-success-at-its-creation"])
def test_a_cancelled_run_outside_the_re_fire_window_is_judged_unchecked_head(rig, change_cancelled, change_success):
    head = ci_head(rig)
    served_runs(rig, head, shape_1405(change_cancelled, change_success))
    result = run_ci_head(rig, head)
    unchecked(result, rig, "run 101 (CI) status=completed conclusion=cancelled")
    assert "superseded:" not in result.stderr


@pytest.mark.parametrize("change_cancelled,change_success", [
    ({}, {"run_attempt": 2}),
    ({"pull_requests": []}, {"pull_requests": []}),
    ({"pull_requests": [{"number": 90}, {"number": 91}]}, {}),
    ({}, {"pull_requests": [{"number": 90}, {"number": 91}]}),
    ({"pull_requests": [{"number": 91}]}, {"pull_requests": [{"number": 90}]}),
], ids=["p6-success-attempt-2", "p8-empty", "p8-two-on-cancelled", "p8-two-on-success", "p8-other-numbers"])
def test_the_re_fire_shape_merges_whatever_pull_requests_lists_unchecked_head(rig, change_cancelled, change_success):
    """A re-run success still supersedes; `pull_requests` is never read."""
    head = ci_head(rig)
    served_runs(rig, head, shape_1405(change_cancelled, change_success))
    result = run_ci_head(rig, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert superseded_line(101, 102, CI_YML, head) in result.stderr.splitlines(), result.stdout


def test_the_unrelated_fallback_binds_the_head_branch_and_drops_a_superseded_cancelled_run(rig):
    """Clause 0 at merge-pr's unrelated-update fallback: the identity read's headRefName is
    passed as the binding, head_branch_problem proves it, and the re-fire shape merges."""
    repo, approved, head = unrelated_history(rig)
    served_runs(rig, head, [
        (101, CI_YML, "2026-10-25T10:01:00Z", "completed", "cancelled", {"updated_at": "2026-10-25T10:02:20Z"}),
        (102, CI_YML, "2026-10-25T10:02:00Z", "completed", "success"),
    ])
    result = unrelated_after_update(rig, repo, approved, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert_unsuffixed(result)
    assert superseded_line(101, 102, CI_YML, head) in result.stderr.splitlines(), result.stdout
    assert "supersession unbound:" not in result.stderr


def test_a_lone_cancelled_run_still_refuses_unchecked_head(rig):
    head = ci_head(rig)
    served_runs(rig, head, [(101, CI_YML, "2026-10-25T10:01:00Z", "completed", "cancelled")])
    unchecked(run_ci_head(rig, head), rig, "run 101 (CI) status=completed conclusion=cancelled")


def test_a_cancelled_run_after_the_only_success_still_refuses_unchecked_head(rig):
    """An earlier success supersedes nothing: the cancelled run is the newer one."""
    head = ci_head(rig)
    served_runs(rig, head, [
        (102, CI_YML, "2026-10-25T10:02:00Z", "completed", "cancelled"),
        (101, CI_YML, "2026-10-25T10:01:00Z", "completed", "success"),
    ])
    result = run_ci_head(rig, head)
    unchecked(result, rig, "run 102 (CI) status=completed conclusion=cancelled")
    assert "superseded:" not in result.stderr


def test_a_cancelled_run_whose_later_run_is_still_in_progress_refuses_unchecked_head(rig):
    head = ci_head(rig)
    served_runs(rig, head, [
        (101, CI_YML, "2026-10-25T10:01:00Z", "completed", "cancelled"),
        (102, CI_YML, "2026-10-25T10:02:00Z", "in_progress", None),
    ])
    unchecked(run_ci_head(rig, head), rig, "run 101 (CI) status=completed conclusion=cancelled")


def test_a_cancelled_run_followed_by_a_same_path_failure_refuses_unchecked_head(rig):
    """The failure is judged; the cancelled run is superseded by no success."""
    head = ci_head(rig)
    served_runs(rig, head, [
        (102, CI_YML, "2026-10-25T10:02:00Z", "completed", "failure"),
        (101, CI_YML, "2026-10-25T10:01:00Z", "completed", "cancelled"),
    ])
    result = run_ci_head(rig, head)
    unchecked(result, rig, "run 102 (CI) status=completed conclusion=failure")
    assert "superseded:" not in result.stderr


def test_a_failure_followed_by_a_same_path_success_still_refuses_unchecked_head(rig):
    """P9: only a cancelled run is ever superseded: the newest run per path does not decide."""
    head = ci_head(rig)
    served_runs(rig, head, [
        (102, CI_YML, "2026-10-25T10:02:00Z", "completed", "success"),
        (101, CI_YML, "2026-10-25T10:01:00Z", "completed", "failure"),
    ])
    unchecked(run_ci_head(rig, head), rig, "run 101 (CI) status=completed conclusion=failure")


def test_a_cancelled_run_whose_later_success_is_another_workflow_refuses_unchecked_head(rig):
    """Supersession is by workflow path: Skills CI's success never stands in for CI."""
    head = ci_head(rig)
    served_runs(rig, head, [
        (102, SKILLS_YML, "2026-10-25T10:02:00Z", "completed", "success"),
        (101, CI_YML, "2026-10-25T10:01:00Z", "completed", "cancelled"),
        (100, CI_YML, "2026-10-25T10:00:30Z", "completed", "success"),
    ])
    unchecked(run_ci_head(rig, head), rig, "run 101 (CI) status=completed conclusion=cancelled")


@pytest.mark.parametrize("path", [None, ""])
def test_a_cancelled_run_and_a_later_success_with_no_path_refuse_unchecked_head(rig, path):
    """A run with a missing or empty path is never superseded and never supersedes another."""
    head = ci_head(rig)
    served_runs(rig, head, [
        (102, path, "2026-10-25T10:02:00Z", "completed", "success"),
        (101, path, "2026-10-25T10:01:00Z", "completed", "cancelled"),
        (100, CI_YML, "2026-10-25T10:00:30Z", "completed", "success"),
    ])
    unchecked(run_ci_head(rig, head), rig, "run 101 (Fixture) status=completed conclusion=cancelled")


def run(run_id, path=CI_YML, created="2026-10-25T10:01:00Z", status="completed", conclusion="success",
        head=SHA, **change):
    doc = run_fields(run_id, path, created, status, conclusion, head)
    doc.pop("name")
    doc.update(change)
    return doc


def supersessions(reader, runs, binding=BIND):
    return [(gone["id"], by["id"]) for gone, by in reader.superseded_cancelled(runs, binding)]


def test_condition_e_superseded_cancelled_names_each_cancelled_run_and_its_earliest_later_success(reader):
    runs = [
        run(101, conclusion="cancelled"),
        run(103, created="2026-10-25T10:02:10Z"),
        run(102, created="2026-10-25T10:02:00Z"),
        run(104, path=SKILLS_YML, conclusion="cancelled"),
        run(105, path=SKILLS_YML, created="2026-10-25T10:02:30Z"),
    ]
    assert supersessions(reader, runs) == [(101, 102), (104, 105)]


def test_condition_e_superseded_cancelled_takes_the_smaller_id_of_two_successes_created_together(reader):
    same = "2026-10-25T10:02:00Z"
    runs = [run(101, conclusion="cancelled"), run(103, created=same), run(102, created=same)]
    assert supersessions(reader, runs) == [(101, 102)]


@pytest.mark.parametrize("binding", [
    None, (), ("roll/fixture",), ("roll/fixture", URL_REPO, "x"), ["roll/fixture", URL_REPO],
    ("", URL_REPO), ("roll/fixture", ""), (None, URL_REPO), ("roll/fixture", None), (7, URL_REPO),
])
def test_condition_e_superseded_cancelled_supersedes_nothing_without_a_binding(reader, binding):
    """P1, rule 1: no binding (or a malformed one), nothing is superseded."""
    runs = [run(101, conclusion="cancelled"), run(102, created="2026-10-25T10:02:00Z")]
    assert supersessions(reader, runs, binding) == []


def test_condition_e_superseded_cancelled_supersedes_under_the_binding(reader):
    runs = [run(101, conclusion="cancelled"), run(102, created="2026-10-25T10:02:00Z")]
    assert supersessions(reader, runs) == [(101, 102)]


@pytest.mark.parametrize("change", [
    {"status": "in_progress", "conclusion": None},
    {"status": "queued", "conclusion": None},
    {"conclusion": "failure"},
    {"conclusion": "cancelled"},
    {"conclusion": "skipped"},
    {"path": SKILLS_YML},
    {"head": OTHER},
    {"path": None},
    {"path": ""},
    {"path": 7},
    {"created": None},
    {"created": "not a time"},
    {"created": "2026-10-25T10:02:00"},
    # P7, rule 6: created before, at, or after the cancelled run's life.
    {"created": "2026-10-25T10:00:00Z"},
    # In the cancelled run's second, with a lower id: created before it.
    {"created": "2026-10-25T10:01:00Z", "id": 100},
    {"created": "2026-10-25T10:02:31Z"},
    # P4, rule 2: another event.
    {"event": "push"},
    {"event": "workflow_dispatch"},
    {"event": "pull_request_target"},
    {"event": None},
    # P5, rule 3: another head branch, a fork head, another repository.
    {"head_branch": "roll/other"},
    {"head_branch": None},
    {"head_repository": {"full_name": "fork/repo"}},
    {"head_repository": None},
    {"repository": {"full_name": "other/repo"}},
    {"repository": None},
])
def test_condition_e_superseded_cancelled_supersedes_nothing_without_a_later_same_path_success(reader, change):
    later_run = dict(path=CI_YML, created="2026-10-25T10:02:00Z", status="completed", conclusion="success", head=SHA)
    fields = {key: value for key, value in change.items() if key in later_run}
    later_run.update(fields)
    other = {key: value for key, value in change.items() if key not in later_run}
    assert supersessions(reader, [run(101, conclusion="cancelled"), run(102, **later_run, **other)]) == []


@pytest.mark.parametrize("change", [
    {"conclusion": "failure"},
    {"conclusion": "timed_out"},
    {"conclusion": "success"},
    {"status": "in_progress", "conclusion": "cancelled"},
    {"path": None},
    {"path": ""},
    {"created": None},
    {"run_id": 0},
    {"run_id": None},
    {"run_id": True},
    # P4, rule 2: a cancelled push run.
    {"event": "push"},
    # P5, rule 3.
    {"head_branch": "roll/other"},
    {"head_repository": {"full_name": "fork/repo"}},
    {"repository": {"full_name": "other/repo"}},
    # P6, rule 5: only the first attempt.
    {"run_attempt": 2},
    {"run_attempt": 0},
    {"run_attempt": None},
    {"run_attempt": "1"},
    {"run_attempt": True},
    {"run_attempt": "<absent>"},
    # Rule 6 needs the cancelled run's last update.
    {"updated_at": None},
    {"updated_at": "2026-10-25T10:02:30"},
    {"updated_at": "not a time"},
    {"updated_at": "2026-10-25T10:01:50Z"},
])
def test_condition_e_superseded_cancelled_supersedes_only_a_completed_cancelled_run_with_a_path(reader, change):
    earlier = dict(run_id=101, path=CI_YML, created="2026-10-25T10:01:00Z", status="completed",
                   conclusion="cancelled")
    extra = {key: value for key, value in change.items() if key not in earlier}
    earlier.update({key: value for key, value in change.items() if key in earlier})
    later_run = run(102, created="2026-10-25T10:02:00Z")
    earlier_path = earlier["path"]
    if earlier_path in (None, ""):
        later_run["path"] = earlier_path
    cancelled = run(**earlier)
    for key, value in extra.items():
        if value == "<absent>":
            del cancelled[key]
        else:
            cancelled[key] = value
    assert supersessions(reader, [cancelled, later_run]) == []


@pytest.mark.parametrize("change_cancelled,change_success", [
    ({}, {"run_attempt": 2}),
    ({}, {"created_at": "2026-10-25T10:02:30Z"}),
    ({}, {"head_repository": {"full_name": URL_REPO.upper()}, "repository": {"full_name": URL_REPO.upper()}}),
    ({"pull_requests": []}, {"pull_requests": []}),
    ({"pull_requests": [{"number": 90}, {"number": 91}]}, {"pull_requests": [{"number": 90}, {"number": 91}]}),
    ({"pull_requests": [{"number": 91}]}, {"pull_requests": [{"number": 90}]}),
    ({"pull_requests": None}, {}),
    ({}, {"pull_requests": "x"}),
], ids=["success-attempt-2", "success-at-the-last-update", "repository-case", "p8-empty", "p8-both",
        "p8-other-numbers", "p8-none", "p8-not-a-list"])
def test_condition_e_superseded_cancelled_supersedes_within_the_re_fire_window(reader, change_cancelled, change_success):
    """A re-run success still supersedes; created_at <= the cancelled run's last update; `pull_requests` is unread."""
    cancelled = run(101, conclusion="cancelled", **change_cancelled)
    success = run(102, created="2026-10-25T10:02:00Z")
    success.update(change_success)
    assert supersessions(reader, [cancelled, success]) == [(101, 102)]


@pytest.mark.parametrize("field,value", [
    ("event", "<absent>"), ("event", None), ("event", ""), ("event", 7),
    ("head_branch", "<absent>"), ("head_branch", None), ("head_branch", ""),
    ("head_repository", "<absent>"), ("head_repository", None), ("head_repository", {}),
    ("head_repository", {"full_name": None}), ("head_repository", {"full_name": ""}),
    ("head_repository", URL_REPO),
    ("repository", "<absent>"), ("repository", None), ("repository", URL_REPO),
])
def test_condition_e_superseded_cancelled_never_reads_a_run_without_its_trigger_scope(reader, field, value):
    """(u) Both runs lack the same scope part: neither is superseded nor supersedes another."""
    runs = [run(101, conclusion="cancelled"), run(102, created="2026-10-25T10:02:00Z")]
    for item in runs:
        if value == "<absent>":
            del item[field]
        else:
            item[field] = value
    assert supersessions(reader, runs) == []


def test_condition_e_superseded_cancelled_never_supersedes_with_or_by_a_push_run(reader):
    """A push success supersedes nothing, and a cancelled push run is never superseded (same branch)."""
    runs = [
        run(101, conclusion="cancelled"),
        run(102, conclusion="cancelled", event="push"),
        run(103, created="2026-10-25T10:01:30Z", event="push"),
        run(104, created="2026-10-25T10:02:00Z"),
    ]
    assert supersessions(reader, runs) == [(101, 104)]


def condition_e_reads(monkeypatch, reader, runs, pulls):
    """post_ready_runs_green's reads, served here: the runs, every job green, and the head-branch list."""
    reads = []

    def pages(condition, endpoint):
        reads.append(endpoint)
        if "/actions/runs?" in endpoint:
            return [{"workflow_runs": runs}]
        if "/jobs?" in endpoint:
            return [{"jobs": [{"name": "test", "conclusion": "success"}]}]
        if "/pulls?" in endpoint:
            return [pulls]
        raise AssertionError(endpoint)

    monkeypatch.setattr(reader, "_json_pages", pages)
    monkeypatch.setattr(
        reader, "_ready_time",
        lambda slug, number: datetime.datetime(2026, 10, 25, 10, 0, tzinfo=datetime.timezone.utc),
    )
    return reads


SELF_PULL = {"number": 7, "state": "open", "closed_at": None, "head": {"ref": "roll/fixture"}}
WINDOW = [
    run(101, conclusion="cancelled", updated_at="2026-10-25T10:02:20Z"),
    run(102, created="2026-10-25T10:02:00Z"),
]


def pulls_reads(reads):
    return [endpoint for endpoint in reads if "/pulls?" in endpoint]


@pytest.mark.parametrize("head_branch", [None, {}], ids=["head_branch-None", "no-keyword"])
def test_condition_e_without_a_head_branch_judges_the_cancelled_run(monkeypatch, reader, capsys, head_branch):
    """P1: train L5 and L6 pass no head branch, so nothing is superseded."""
    reads = condition_e_reads(monkeypatch, reader, [dict(item) for item in WINDOW], [SELF_PULL])
    kwargs = {} if head_branch == {} else {"head_branch": head_branch}
    with pytest.raises(reader.Refusal, match="workflow run 101 status='completed' conclusion='cancelled'"):
        reader.post_ready_runs_green(URL_REPO, 7, SHA, {}, {}, **kwargs)
    assert pulls_reads(reads) == []
    assert "superseded:" not in capsys.readouterr().err


def test_condition_e_with_a_proved_head_branch_drops_the_superseded_run(monkeypatch, reader, capsys):
    reads = condition_e_reads(monkeypatch, reader, [dict(item) for item in WINDOW], [SELF_PULL])
    reader.post_ready_runs_green(URL_REPO, 7, SHA, {}, {}, head_branch="roll/fixture")
    assert pulls_reads(reads) == [
        "repos/example/repo/pulls?head=example%3Aroll%2Ffixture&state=all&per_page=100"]
    assert superseded_line(101, 102, CI_YML, SHA) in capsys.readouterr().err.splitlines()


@pytest.mark.parametrize("pulls,problem", [
    ([SELF_PULL, {"number": 91, "state": "open", "closed_at": None, "head": {"ref": "roll/fixture"}}],
     "pull request #91 also open on head branch roll/fixture"),
    ([SELF_PULL, {"number": 91, "state": "closed", "closed_at": "2026-10-25T10:05:00Z",
                  "head": {"ref": "roll/fixture"}}],
     "pull request #91 on head branch roll/fixture closed at or after the oldest run on its head "
     "(2026-10-25T10:05:00Z)"),
    ([], "pull request list for head example:roll/fixture does not list #7"),
], ids=["p2-another-open", "p3-closed-after-the-oldest-run", "not-listed"])
def test_condition_e_with_an_unproved_head_branch_judges_the_cancelled_run(monkeypatch, reader, capsys, pulls, problem):
    """P2, P3: the head branch is not this pull request's alone, so nothing is superseded."""
    condition_e_reads(monkeypatch, reader, [dict(item) for item in WINDOW], pulls)
    with pytest.raises(reader.Refusal, match="workflow run 101 status='completed' conclusion='cancelled'"):
        reader.post_ready_runs_green(URL_REPO, 7, SHA, {}, {}, head_branch="roll/fixture")
    err = capsys.readouterr().err
    assert "superseded:" not in err
    assert unproved_line(problem) in err.splitlines(), err


def test_condition_e_checks_every_run_head_before_any_supersession(monkeypatch, reader, capsys):
    """(h) under a proved binding: a cancelled run naming another head refuses on its head."""
    runs = [run(101, conclusion="cancelled", head="f" * 40, updated_at="2026-10-25T10:02:20Z"),
            run(102, created="2026-10-25T10:02:00Z")]
    condition_e_reads(monkeypatch, reader, runs, [SELF_PULL])
    with pytest.raises(reader.Refusal, match="workflow run 101 names head %r" % ("f" * 40)):
        reader.post_ready_runs_green(URL_REPO, 7, SHA, {}, {}, head_branch="roll/fixture")
    assert "superseded:" not in capsys.readouterr().err


def test_condition_e_reads_the_head_branch_list_only_when_a_run_would_be_dropped(monkeypatch, reader):
    reads = condition_e_reads(monkeypatch, reader, [run(102, created="2026-10-25T10:02:00Z")], [SELF_PULL])
    reader.post_ready_runs_green(URL_REPO, 7, SHA, {}, {}, head_branch="roll/fixture")
    assert pulls_reads(reads) == []


# MERGE-GATE-SKIPPED-SUPERSEDE1: a run that succeeded with a skipped job (a
# path-filtered run whose long suite did not run) is dropped from condition
# (e) only when a later bound run of the same workflow on the same head ran
# every job and every job succeeded (superseded_skipped). A run with any job
# that concluded other than success or skipped is never dropped, and the
# superseding run stays judged. PR 1462's shape: Skills CI run 44350217079
# concluded success with "skills test suites (3)" skipped; the full run
# 44354773925 on the same head was 7/7 success.

SUITE_3 = "skills test suites (3)"
LINTS = "skills lints"
ADMISSION_STEP = "Long tier: gate reads this head"
# Skills CI's required jobs as _required_jobs_at maps them: a long job, and
# the admission job whose admitting step must succeed too.
SKILLS_REQUIRED = {SKILLS_YML: {SUITE_3: None, LINTS: ADMISSION_STEP}}


def skills_job(name, conclusion="success", admission="success"):
    """A Skills CI job; the lints job carries its admitting step."""
    job = {"name": name, "conclusion": conclusion}
    if name == LINTS:
        job["steps"] = [{"name": ADMISSION_STEP, "conclusion": admission}]
    return job


# K: success, the required long job skipped. S: every job success.
PATH_FILTERED = [skills_job(LINTS), skills_job(SUITE_3, "skipped")]
FULL = [skills_job(LINTS), skills_job(SUITE_3)]


def skipped_line(run_id, by, path, head):
    return (f"superseded: workflow run {run_id} (skipped jobs) is not judged: run {by}, "
            f"a later full success of {path} on {head}, supersedes it")


def unbound_line(problem):
    return f"supersession unbound: head branch unreadable: {problem}; no run is superseded"


def skipped_reads(monkeypatch, reader, runs, jobs, pulls=(SELF_PULL,)):
    """post_ready_runs_green's reads, served here: the runs, each run's own jobs, and the head-branch list."""
    reads = []

    def pages(condition, endpoint):
        reads.append(endpoint)
        if "/actions/runs?" in endpoint:
            return [{"workflow_runs": runs}]
        found = re.search(r"/actions/runs/([0-9]+)/jobs\?", endpoint)
        if found:
            page = jobs[int(found.group(1))]
            return page if isinstance(page, list) else [page]
        if "/pulls?" in endpoint:
            return [list(pulls)]
        raise AssertionError(endpoint)

    monkeypatch.setattr(reader, "_json_pages", pages)
    monkeypatch.setattr(
        reader, "_ready_time",
        lambda slug, number: datetime.datetime(2026, 10, 25, 10, 0, tzinfo=datetime.timezone.utc),
    )
    return reads


def jobs_page(jobs):
    return {"jobs": [dict(job) for job in jobs]}


def shape_1462(k_jobs=PATH_FILTERED, s_jobs=FULL, k=None, s=None):
    """K (101) then S (102), both Skills CI on the head, and each one's jobs."""
    runs = [
        run(101, path=SKILLS_YML, created="2026-10-25T10:01:00Z"),
        run(102, path=SKILLS_YML, created="2026-10-25T10:02:00Z"),
    ]
    runs[0].update(k or {})
    runs[1].update(s or {})
    return runs, {101: jobs_page(k_jobs), 102: jobs_page(s_jobs)}


def judge(reader, head_branch="roll/fixture", required=None):
    reader.post_ready_runs_green(
        URL_REPO, 7, SHA, SKILLS_REQUIRED if required is None else required, {}, head_branch=head_branch,
    )


K_SKIPPED = "workflow run 101 job skills test suites \\(3\\) conclusion='skipped'"


def test_condition_e_a_path_filtered_run_alone_refuses_on_its_skipped_required_job(monkeypatch, reader, capsys):
    """The control: without a later full success, K's skipped required job refuses as before."""
    runs, jobs = shape_1462()
    skipped_reads(monkeypatch, reader, runs[:1], jobs)
    with pytest.raises(reader.Refusal, match=K_SKIPPED):
        judge(reader)
    assert "superseded:" not in capsys.readouterr().err


def test_condition_e_a_later_full_success_supersedes_the_path_filtered_run(monkeypatch, reader, capsys):
    """PR 1462's shape, bound: K is dropped and named on stderr; S is judged and passes."""
    runs, jobs = shape_1462()
    reads = skipped_reads(monkeypatch, reader, runs, jobs)
    judge(reader)
    err = capsys.readouterr().err
    assert skipped_line(101, 102, SKILLS_YML, SHA) in err.splitlines(), err
    assert pulls_reads(reads) == [
        "repos/example/repo/pulls?head=example%3Aroll%2Ffixture&state=all&per_page=100"]
    # S's jobs are read again by the judging loop: the superseding run is judged.
    assert reads.count("repos/example/repo/actions/runs/102/jobs?per_page=100") == 2


def test_condition_e_a_whole_run_skipped_is_superseded_by_a_full_success(monkeypatch, reader, capsys):
    """A draft run that skipped its only job yields to a later full run on the head."""
    runs, jobs = shape_1462(k_jobs=[skills_job(SUITE_3, "skipped")], k={"conclusion": "skipped"})
    skipped_reads(monkeypatch, reader, runs, jobs)
    assert [(k["id"], s["id"]) for k, s in reader.superseded_skipped(runs, BIND, URL_REPO)] == [(101, 102)]
    judge(reader)
    assert skipped_line(101, 102, SKILLS_YML, SHA) in capsys.readouterr().err.splitlines()
    verdict, _ = direct_verdict(monkeypatch, runs, jobs)
    assert verdict[0] == "green", verdict


def test_condition_e_a_whole_run_skipped_without_a_later_success_refuses(monkeypatch, reader, capsys):
    runs, jobs = shape_1462(k_jobs=[skills_job(SUITE_3, "skipped")], k={"conclusion": "skipped"})
    skipped_reads(monkeypatch, reader, runs[:1], jobs)
    assert reader.superseded_skipped(runs[:1], BIND, URL_REPO) == []
    with pytest.raises(reader.Refusal, match="workflow run 101 status='completed' conclusion='skipped'"):
        judge(reader)
    assert "superseded:" not in capsys.readouterr().err


def test_condition_e_a_whole_run_skipped_with_zero_jobs_is_not_superseded(monkeypatch, reader, capsys):
    runs, jobs = shape_1462(k_jobs=[], k={"conclusion": "skipped"})
    skipped_reads(monkeypatch, reader, runs, jobs)
    assert reader.superseded_skipped(runs, BIND, URL_REPO) == []
    with pytest.raises(reader.Refusal, match="workflow run 101 status='completed' conclusion='skipped'"):
        judge(reader)
    assert "superseded:" not in capsys.readouterr().err


@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled", "neutral", None])
def test_condition_e_a_whole_run_skipped_with_a_non_skipped_job_is_not_superseded(
    monkeypatch, reader, capsys, conclusion
):
    runs, jobs = shape_1462(
        k_jobs=[skills_job(SUITE_3, "skipped"), skills_job(LINTS, conclusion)],
        k={"conclusion": "skipped"},
    )
    skipped_reads(monkeypatch, reader, runs, jobs)
    assert reader.superseded_skipped(runs, BIND, URL_REPO) == []
    with pytest.raises(reader.Refusal, match="workflow run 101 status='completed' conclusion='skipped'"):
        judge(reader)
    assert "superseded:" not in capsys.readouterr().err


def test_condition_e_a_whole_run_skipped_is_not_superseded_by_another_workflow(monkeypatch, reader, capsys):
    runs, jobs = shape_1462(
        k_jobs=[skills_job(SUITE_3, "skipped")], k={"conclusion": "skipped"}, s={"path": CI_YML},
    )
    skipped_reads(monkeypatch, reader, runs, jobs)
    assert reader.superseded_skipped(runs, BIND, URL_REPO) == []
    with pytest.raises(reader.Refusal, match="workflow run 101 status='completed' conclusion='skipped'"):
        judge(reader)
    assert "superseded:" not in capsys.readouterr().err


def test_condition_e_a_whole_run_skipped_needs_a_later_success_without_skipped_jobs(monkeypatch, reader, capsys):
    runs, jobs = shape_1462(
        k_jobs=[skills_job(SUITE_3, "skipped")], k={"conclusion": "skipped"}, s_jobs=PATH_FILTERED,
    )
    skipped_reads(monkeypatch, reader, runs, jobs)
    assert reader.superseded_skipped(runs, BIND, URL_REPO) == []
    with pytest.raises(reader.Refusal, match="workflow run 101 status='completed' conclusion='skipped'"):
        judge(reader)
    assert "superseded:" not in capsys.readouterr().err


@pytest.mark.parametrize("conclusion", [
    "neutral", "cancelled", "failure", "timed_out", "action_required", "stale", None, "unknown",
])
def test_condition_e_a_non_success_or_skipped_run_is_not_superseded_even_if_every_job_skipped(
    monkeypatch, reader, conclusion
):
    runs, jobs = shape_1462(k_jobs=[skills_job(SUITE_3, "skipped")], k={"conclusion": conclusion})
    skipped_reads(monkeypatch, reader, runs, jobs)
    assert reader.superseded_skipped(runs, BIND, URL_REPO) == []


def test_condition_e_a_whole_run_skipped_chain_keeps_the_final_full_success(monkeypatch, reader, capsys):
    runs, jobs = shape_1462(
        k_jobs=[skills_job(SUITE_3, "skipped")], k={"conclusion": "skipped"}, s_jobs=PATH_FILTERED,
    )
    runs.append(run(103, path=SKILLS_YML, created="2026-10-25T10:03:00Z"))
    jobs[103] = jobs_page(FULL)
    reads = skipped_reads(monkeypatch, reader, runs, jobs)
    assert [(k["id"], s["id"]) for k, s in reader.superseded_skipped(runs, BIND, URL_REPO)] == [
        (101, 103), (102, 103),
    ]
    judge(reader)
    err = capsys.readouterr().err.splitlines()
    assert skipped_line(101, 103, SKILLS_YML, SHA) in err
    assert skipped_line(102, 103, SKILLS_YML, SHA) in err
    assert reads.count(jobs_endpoint(103)) == 3  # Two supersession calls, then S2's own judgment.
    verdict, _ = direct_verdict(monkeypatch, runs, jobs)
    assert verdict[0] == "green", verdict


def test_condition_e_a_later_success_with_a_skipped_job_does_not_supersede(monkeypatch, reader, capsys):
    """Clause 4: one skipped job in S (here a job outside the required set) disqualifies it.

    K is then judged: a cheap-tier run, neutral, and S certifies the head (A2).
    """
    runs, jobs = shape_1462(s_jobs=[*FULL, skills_job("skills docs", "skipped")])
    skipped_reads(monkeypatch, reader, runs, jobs)
    assert [(k["id"], s["id"]) for k, s in reader.superseded_skipped(runs, BIND, URL_REPO)] == []
    judge(reader)
    assert "superseded:" not in capsys.readouterr().err


def test_condition_e_a_later_success_with_no_jobs_does_not_supersede(monkeypatch, reader, capsys):
    """Clause 4: S needs at least one job; K is neutral and S refuses on its own empty job list."""
    runs, jobs = shape_1462(s_jobs=[])
    skipped_reads(monkeypatch, reader, runs, jobs)
    with pytest.raises(reader.Refusal, match="workflow run 102 has no jobs"):
        judge(reader)
    assert "superseded:" not in capsys.readouterr().err


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "neutral", None])
def test_condition_e_a_run_with_a_job_other_than_success_or_skipped_is_never_superseded(
    monkeypatch, reader, capsys, conclusion
):
    """Clause 3: K refuses on its own failed job, whatever later success follows."""
    runs, jobs = shape_1462(k_jobs=[skills_job("skills docs", conclusion), *PATH_FILTERED])
    skipped_reads(monkeypatch, reader, runs, jobs)
    with pytest.raises(reader.Refusal, match="workflow run 101 job skills docs conclusion=%r" % conclusion):
        judge(reader)
    assert "superseded:" not in capsys.readouterr().err


def test_condition_e_a_run_with_no_skipped_job_is_not_superseded(reader, monkeypatch):
    """Clause 3: at least one of K's jobs is skipped; a fully green K is judged, and passes."""
    runs, jobs = shape_1462(k_jobs=FULL)
    skipped_reads(monkeypatch, reader, runs, jobs)
    assert [(k["id"], s["id"]) for k, s in reader.superseded_skipped(runs, BIND, URL_REPO)] == []


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "skipped", "neutral"])
def test_condition_e_a_path_filtered_run_whose_run_did_not_succeed_is_not_superseded(
    monkeypatch, reader, capsys, conclusion
):
    """Clause 3: K's run conclusion must be success; it refuses on its own conclusion.

    (A cancelled K is cancelled supersession's case, under its own rules.)
    """
    runs, jobs = shape_1462(k={"conclusion": conclusion})
    skipped_reads(monkeypatch, reader, runs, jobs)
    with pytest.raises(reader.Refusal, match="workflow run 101 status='completed' conclusion=%r" % conclusion):
        judge(reader)
    assert "(skipped jobs)" not in capsys.readouterr().err


@pytest.mark.parametrize("change,reason", [
    ({"conclusion": "failure"}, "workflow run 102 status='completed' conclusion='failure'"),
    ({"status": "in_progress", "conclusion": None}, "workflow run 102 status='in_progress' conclusion=None"),
])
def test_condition_e_a_later_run_that_did_not_succeed_does_not_supersede(monkeypatch, reader, capsys, change, reason):
    """Clause 4: S's run is completed with conclusion success, whatever its jobs say. K is
    neutral, and S refuses on its own status."""
    runs, jobs = shape_1462(s=change)
    skipped_reads(monkeypatch, reader, runs, jobs)
    with pytest.raises(reader.Refusal, match=re.escape(reason)):
        judge(reader)
    assert "superseded:" not in capsys.readouterr().err


@pytest.mark.parametrize("s_created,pairs", [
    ("2026-10-25T10:00:30Z", []),
    # The same second as K, with the higher id: created after K.
    ("2026-10-25T10:01:00Z", [(101, 102)]),
], ids=["before", "same-second"])
def test_condition_e_a_full_success_created_before_the_path_filtered_run_certifies_beside_it(
    monkeypatch, reader, capsys, s_created, pairs
):
    """Clause 5: S supersedes K only when created after K (a same-second pair by run id).
    Either way the head certifies (A3): K is a cheap-tier run, neutral, and S is full."""
    runs, jobs = shape_1462(s={"created_at": s_created})
    skipped_reads(monkeypatch, reader, runs, jobs)
    assert [(k["id"], s["id"]) for k, s in reader.superseded_skipped(runs, BIND, URL_REPO)] == pairs
    judge(reader)
    err = capsys.readouterr().err.splitlines()
    assert (skipped_line(101, 102, SKILLS_YML, SHA) in err) == bool(pairs), err


def test_condition_e_a_full_success_of_another_workflow_does_not_supersede(monkeypatch, reader, capsys):
    """Clause 2: CI's full success never stands in for Skills CI."""
    runs, jobs = shape_1462(s={"path": CI_YML})
    skipped_reads(monkeypatch, reader, runs, jobs)
    with pytest.raises(reader.Refusal, match=K_SKIPPED):
        judge(reader)
    assert "superseded:" not in capsys.readouterr().err


@pytest.mark.parametrize("change", [
    {"event": "push"},
    {"head_branch": "roll/other"},
    {"head_repository": {"full_name": "fork/repo"}},
    {"repository": {"full_name": "other/repo"}},
])
def test_condition_e_a_full_success_outside_the_binding_does_not_supersede(monkeypatch, reader, capsys, change):
    """Clause 2: S needs a _supersession_key under the binding. On the direct path S is not
    bound either, so the binding drops it and K, a cheap-tier run alone, refuses."""
    runs, jobs = shape_1462(s=change)
    skipped_reads(monkeypatch, reader, runs, jobs)
    assert reader.superseded_skipped(runs, BIND, URL_REPO) == []
    verdict, _ = direct_verdict(monkeypatch, runs, jobs)
    assert verdict == ("refused", f"run 101 ({SKILLS_YML}) job {SUITE_3} conclusion=skipped", []), verdict
    assert "superseded:" not in capsys.readouterr().err


def test_condition_e_without_a_head_branch_a_path_filtered_run_is_judged(monkeypatch, reader, capsys):
    """Clause 1: no binding, nothing dropped, and neither a job list nor the head-branch list is read for it.

    K is judged once, by the judging loop: neutral, and S certifies the head.
    """
    runs, jobs = shape_1462()
    reads = skipped_reads(monkeypatch, reader, runs, jobs)
    judge(reader, head_branch=None)
    assert pulls_reads(reads) == []
    assert reads.count("repos/example/repo/actions/runs/101/jobs?per_page=100") == 1
    assert "superseded:" not in capsys.readouterr().err


@pytest.mark.parametrize("pulls,problem", [
    ([SELF_PULL, {"number": 91, "state": "open", "closed_at": None, "head": {"ref": "roll/fixture"}}],
     "pull request #91 also open on head branch roll/fixture"),
    ([SELF_PULL, {"number": 91, "state": "closed", "closed_at": "2026-10-25T10:05:00Z",
                  "head": {"ref": "roll/fixture"}}],
     "pull request #91 on head branch roll/fixture closed at or after the oldest run on its head "
     "(2026-10-25T10:05:00Z)"),
    ([], "pull request list for head example:roll/fixture does not list #7"),
], ids=["another-open", "closed-after-the-oldest-run", "not-listed"])
def test_condition_e_with_an_unproved_head_branch_a_path_filtered_run_is_judged(
    monkeypatch, reader, capsys, pulls, problem
):
    """Clause 1: head_branch_problem refuses the binding, so nothing is dropped and UNPROVED_NOTE says why.

    K is judged: a cheap-tier run is neutral without any binding, and S certifies the head.
    """
    runs, jobs = shape_1462()
    skipped_reads(monkeypatch, reader, runs, jobs, pulls)
    judge(reader)
    err = capsys.readouterr().err
    assert "superseded:" not in err
    assert unproved_line(problem) in err.splitlines(), err


def test_condition_e_the_superseding_run_is_judged_on_its_own_admission_step(monkeypatch, reader, capsys):
    """S's jobs all succeeded, so it supersedes K; its skipped admitting step then refuses S itself."""
    runs, jobs = shape_1462(s_jobs=[skills_job(LINTS, admission="skipped"), skills_job(SUITE_3)])
    skipped_reads(monkeypatch, reader, runs, jobs)
    with pytest.raises(
        reader.Refusal,
        match="workflow run 102 job skills lints step 'Long tier: gate reads this head' conclusion='skipped'",
    ):
        judge(reader)
    assert skipped_line(101, 102, SKILLS_YML, SHA) in capsys.readouterr().err.splitlines()


@pytest.mark.parametrize("page,reason", [
    ({"jobs": "not a list"}, "workflow run 101 jobs page is malformed"),
    ({"jobs": ["not a job"]}, "workflow run 101 has a malformed job"),
], ids=["page", "job"])
def test_condition_e_a_malformed_jobs_page_read_for_supersession_refuses_by_name(
    monkeypatch, reader, capsys, page, reason
):
    """Fail-closed: K's unreadable job list refuses under (e); it never drops K."""
    runs, jobs = shape_1462()
    jobs[101] = page
    reads = skipped_reads(monkeypatch, reader, runs, jobs)
    with pytest.raises(reader.Refusal, match="unrelated_update_refused: e " + reason):
        judge(reader)
    assert pulls_reads(reads) == []
    assert "superseded:" not in capsys.readouterr().err


def test_condition_e_superseded_skipped_takes_the_earliest_qualifying_full_success(monkeypatch, reader):
    """Clause 6: the earliest S that qualifies (created_at, then id); a non-qualifying earlier S is passed over."""
    runs = [
        run(101, path=SKILLS_YML, created="2026-10-25T10:01:00Z"),
        run(105, path=SKILLS_YML, created="2026-10-25T10:03:00Z"),
        run(104, path=SKILLS_YML, created="2026-10-25T10:03:00Z"),
        run(102, path=SKILLS_YML, created="2026-10-25T10:02:00Z"),
    ]
    jobs = {101: jobs_page(PATH_FILTERED), 102: jobs_page(PATH_FILTERED), 104: jobs_page(FULL), 105: jobs_page(FULL)}
    skipped_reads(monkeypatch, reader, runs, jobs)
    pairs = [(k["id"], s["id"]) for k, s in reader.superseded_skipped(runs, BIND, URL_REPO)]
    assert pairs == [(101, 104), (102, 104)]


@pytest.mark.parametrize("binding", [None, (), ("roll/fixture",), ("", URL_REPO), ("roll/fixture", None)])
def test_condition_e_superseded_skipped_reads_nothing_without_a_binding(monkeypatch, reader, binding):
    runs, jobs = shape_1462()
    reads = skipped_reads(monkeypatch, reader, runs, jobs)
    assert reader.superseded_skipped(runs, binding, URL_REPO) == []
    assert reads == []


def test_condition_e_cancelled_and_skipped_supersession_drop_together_under_one_proof(monkeypatch, reader, capsys):
    """Both kinds in one judgment: one head-branch read, both runs named, both later runs judged."""
    runs, jobs = shape_1462()
    runs += [
        run(201, conclusion="cancelled", updated_at="2026-10-25T10:02:20Z"),
        run(202, created="2026-10-25T10:02:00Z"),
    ]
    jobs[202] = jobs_page([{"name": "test", "conclusion": "success"}])
    reads = skipped_reads(monkeypatch, reader, runs, jobs)
    judge(reader)
    err = capsys.readouterr().err.splitlines()
    assert superseded_line(201, 202, CI_YML, SHA) in err
    assert skipped_line(101, 102, SKILLS_YML, SHA) in err
    assert len(pulls_reads(reads)) == 1


# GATE-TESTDOCS1: skipped-job supersession on merge-pr's direct path, and a
# chain. The direct path (merge_pr_runs.py) passes the proved head branch, so
# a run that succeeded with a skipped job is dropped there too when a later
# full success of its workflow supersedes it. In a chain (a cancelled run C
# superseded by a success S with a skipped job, and S by a later full success
# S2) C and S are dropped and only S2, the last run, is judged. A failing
# superseding run below is not a failed run (a failed run never supersedes):
# every job of it succeeded, and it fails its own judgment on its skipped
# admitting step, as in
# test_condition_e_the_superseding_run_is_judged_on_its_own_admission_step.

# Every job succeeded; the admitting step of the lints job was skipped.
SKIPPED_ADMISSION = [skills_job(LINTS, admission="skipped"), skills_job(SUITE_3)]


def admission_reason(run_id):
    """The reader's condition (e) reason for run `run_id`'s skipped admitting step."""
    return f"workflow run {run_id} job {LINTS} step {ADMISSION_STEP!r} conclusion='skipped'"


def jobs_endpoint(run_id):
    return f"repos/example/repo/actions/runs/{run_id}/jobs?per_page=100"


def direct_checker(monkeypatch, scripts=SCRIPT.parent):
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.setitem(sys.modules, "merge_pr_runs_review_receipts", None)
    spec = importlib.util.spec_from_file_location("merge_pr_runs_under_test", scripts / "merge_pr_runs.py")
    direct = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(direct)
    return direct


def direct_verdict(monkeypatch, runs, jobs):
    """The direct path on Skills CI, with a fresh reader for each judgment."""
    direct = direct_checker(monkeypatch)
    fresh = direct.load_reader()
    reads = skipped_reads(monkeypatch, fresh, runs, jobs)
    verdict = direct.bound_runs_verdict(
        fresh, URL_REPO, 7, SHA, "roll/fixture", URL_REPO, SKILLS_REQUIRED, {SKILLS_YML: "Skills CI"},
    )
    return verdict, reads


PAGES_POLICY = "merge-pr-expected-skips.guard.json"
HOARD = "smithadifd/hoard"
DOCS_RUN = 50709558138
DOCS_PATH = ".github/workflows/docs.yml"
DEPLOY_REFUSAL = "run 50709558138 (Docs) job Deploy to Pages conclusion=skipped"
HOARD_EXPECTED = {CI_YML: "CI", DOCS_PATH: "Docs", ".github/workflows/pr-title.yml": "PR Title"}


def hoard_verdict(monkeypatch, data, *, scripts=SCRIPT.parent, slug=HOARD, siblings=()):
    direct = direct_checker(monkeypatch, scripts)
    fresh = direct.load_reader()
    pr = data["pr"]
    # The capture has no sibling query. Serve this PR alone unless testing a collision.
    pulls = [{"number": pr["number"], "head": {"ref": pr["headRefName"]}}, *siblings]
    jobs = {int(key): page for key, page in data["jobs"].items()}
    skipped_reads(monkeypatch, fresh, data["workflow_runs"], jobs, pulls)
    return direct.bound_runs_verdict(
        fresh, slug, pr["number"], pr["headRefOid"], pr["headRefName"], slug,
        {CI_YML: None, SKILLS_YML: None}, HOARD_EXPECTED,
    )


def test_hoard_declared(monkeypatch):
    data = receipt_rig.hoard_pr()
    verdict = hoard_verdict(monkeypatch, data)
    assert verdict == ("green", "", [
        (CI_YML, 50709558132, "CI"), (DOCS_PATH, DOCS_RUN, "Docs"),
        (".github/workflows/pr-title.yml", 50709558151, "PR Title"),
    ]), verdict


def test_hoard_undeclared(monkeypatch, tmp_path):
    scripts = receipt_rig.make(tmp_path)
    other = dict(repo=HOARD, workflow="Docs", job="Publish", event="pull_request")
    (scripts / PAGES_POLICY).write_text(json.dumps({"version": 1, "entries": [other]}))
    verdict = hoard_verdict(monkeypatch, receipt_rig.hoard_pr(), scripts=scripts)
    assert verdict == ("refused", DEPLOY_REFUSAL, []), verdict


def test_hoard_raw_evidence(monkeypatch, reader):
    data = receipt_rig.hoard_pr()
    assert hoard_verdict(monkeypatch, data).state == "green"
    assert data == receipt_rig.hoard_pr(), "the direct path changed the recorded evidence"
    pr = data["pr"]
    bound = [run for run in data["workflow_runs"] if run["event"] == "pull_request"]
    skipped_reads(monkeypatch, reader, bound, {int(k): v for k, v in data["jobs"].items()})
    with pytest.raises(reader.Refusal) as refused:
        reader.post_ready_runs_green(HOARD, pr["number"], pr["headRefOid"], {}, HOARD_EXPECTED)
    assert str(refused.value).endswith("workflow run 50709558138 job Deploy to Pages conclusion='skipped'")


@pytest.mark.parametrize("slug", ["other/repo", "x" + HOARD, HOARD + "s", HOARD.upper()])
def test_hoard_exact_repo(monkeypatch, slug):
    data = receipt_rig.hoard_pr()
    for entry in data["workflow_runs"]:
        entry.update(repository={"full_name": slug}, head_repository={"full_name": slug})
    verdict = hoard_verdict(monkeypatch, data, slug=slug)
    assert verdict == ("refused", DEPLOY_REFUSAL, []), verdict


@pytest.mark.parametrize("workflow,job", [
    ("Publish", "Deploy to Pages"), ("docs", "Deploy to Pages"), ("Docs", "deploy to pages"),
    (None, "Deploy to Pages"), ("Docs", ["Deploy to Pages"]),
])
def test_hoard_exact_names(monkeypatch, workflow, job):
    data = receipt_rig.hoard_pr()
    data["workflow_runs"][1]["name"] = workflow
    data["jobs"][str(DOCS_RUN)]["jobs"][1]["name"] = job
    verdict = hoard_verdict(monkeypatch, data)
    reason = f"run {DOCS_RUN} ({workflow or DOCS_PATH}) job {job} conclusion=skipped"
    assert verdict == ("refused", reason, []), verdict


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "PULL_REQUEST"])
def test_hoard_event(monkeypatch, event):
    data = receipt_rig.hoard_pr()
    docs = data["workflow_runs"][1]
    docs["event"] = event
    verdict = hoard_verdict(monkeypatch, data)
    assert verdict == ("not_yet", f"run {DOCS_RUN} (Docs) event={event} not pull_request", []), verdict
    # Binding normally drops this run before the independent match can see it.
    direct = direct_checker(monkeypatch)
    pages = [data["jobs"][str(DOCS_RUN)]]
    judged = direct.judging_pages(pages, HOARD, docs, direct.expected_skips())
    assert judged is pages, "a non-PR event qualified for a declared skip"


@pytest.mark.parametrize("status,conclusion", [
    ("in_progress", "success"), ("completed", "failure"),
])
def test_hoard_run_state(monkeypatch, status, conclusion):
    # The reader normally refuses before fetching jobs. Isolate each guard in the page adapter.
    data = receipt_rig.hoard_pr()
    pr = data["pr"]
    docs = dict(data["workflow_runs"][1], status=status, conclusion=conclusion)
    pages = [data["jobs"][str(DOCS_RUN)]]
    direct = direct_checker(monkeypatch)
    fresh = direct.load_reader()
    skipped_reads(monkeypatch, fresh, [docs], {DOCS_RUN: pages})
    runs = direct.RunFilter(fresh, pr["headRefOid"], pr["headRefName"], HOARD, HOARD)
    direct.install_judgment(runs, {}, direct.expected_skips())
    fresh._json_pages("e", f"repos/{HOARD}/actions/runs?head_sha={runs.sha}&per_page=100")
    assert runs.kept == [docs]
    judged = fresh._json_pages("e", f"repos/{HOARD}/actions/runs/{DOCS_RUN}/jobs?per_page=100")
    assert judged is pages, f"declared skip applied to {status}/{conclusion}"


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "neutral", None, "unknown"])
def test_hoard_only_skipped(monkeypatch, conclusion):
    data = receipt_rig.hoard_pr()
    data["jobs"][str(DOCS_RUN)]["jobs"][1]["conclusion"] = conclusion
    verdict = hoard_verdict(monkeypatch, data)
    reason = f"run {DOCS_RUN} (Docs) job Deploy to Pages conclusion={conclusion}"
    assert verdict == ("refused", reason, []), verdict


def test_hoard_build_skipped(monkeypatch):
    data = receipt_rig.hoard_pr()
    data["jobs"][str(DOCS_RUN)]["jobs"][0]["conclusion"] = "skipped"
    verdict = hoard_verdict(monkeypatch, data)
    assert verdict == ("refused", f"run {DOCS_RUN} (Docs) job Build conclusion=skipped", []), verdict


def test_hoard_no_invented_jobs(monkeypatch):
    data = receipt_rig.hoard_pr()
    jobs = data["jobs"][str(DOCS_RUN)]["jobs"]
    jobs.pop()
    assert hoard_verdict(monkeypatch, data).state == "green"
    jobs.clear()
    verdict = hoard_verdict(monkeypatch, data)
    assert verdict == ("refused", f"workflow run {DOCS_RUN} has no jobs", []), verdict


@pytest.mark.parametrize("bad,reason", [
    (None, "jobs page is malformed"), ({"jobs": {}}, "jobs page is malformed"),
    ({"jobs": [None]}, "has a malformed job"),
])
def test_hoard_later_page(monkeypatch, bad, reason):
    data = receipt_rig.hoard_pr()
    build, deploy = data["jobs"][str(DOCS_RUN)]["jobs"]
    pages = [{"jobs": [build]}, {"jobs": [deploy]}]
    data["jobs"][str(DOCS_RUN)] = pages
    assert hoard_verdict(monkeypatch, data).state == "green"
    pages.append(bad)
    verdict = hoard_verdict(monkeypatch, data)
    assert verdict == ("refused", f"workflow run {DOCS_RUN} {reason}", []), verdict


def test_hoard_ambiguous_run(monkeypatch):
    data = receipt_rig.hoard_pr()
    data["workflow_runs"].append(dict(data["workflow_runs"][1], name="Publish"))
    verdict = hoard_verdict(monkeypatch, data)
    assert verdict == ("refused", f"ambiguous workflow run id {DOCS_RUN}", []), verdict


@pytest.mark.parametrize("change,problem", [
    ({"head_sha": OTHER}, f"head_sha {OTHER} is not ff1306304a0e151183e983085172e40d10a543c9"),
    ({"head_branch": "other"}, f"head other@{HOARD} is not this pull request's"),
    ({"head_repository": {"full_name": "o/r"}}, "head fix/fresh-install-release-status@o/r is not this pull request's"),
    ({"repository": {"full_name": "o/r"}}, f"repository o/r is not {HOARD}"),
])
def test_hoard_binding(monkeypatch, change, problem):
    data = receipt_rig.hoard_pr()
    data["workflow_runs"][1].update(change)
    verdict = hoard_verdict(monkeypatch, data)
    assert verdict == ("not_yet", f"run {DOCS_RUN} (Docs) {problem}", []), verdict


@pytest.mark.parametrize("closed", [None, "2026-12-21T01:45:15Z", "2026-12-21T01:45:14Z"])
def test_hoard_sibling(monkeypatch, closed):
    data = receipt_rig.hoard_pr()
    sibling = {"number": 512, "state": "closed" if closed else "open", "closed_at": closed}
    verdict = hoard_verdict(monkeypatch, data, siblings=[sibling])
    branch = data["pr"]["headRefName"]
    if closed is None:
        reason = f"pull request #512 also open on head branch {branch}"
    elif closed == data["workflow_runs"][1]["created_at"]:
        reason = f"pull request #512 on head branch {branch} closed at or after the oldest run on its head ({closed})"
    else:
        assert verdict.state == "green", verdict
        return
    assert verdict == ("refused", reason, []), verdict


def test_hoard_raw_supersession(monkeypatch):
    data = receipt_rig.hoard_pr()
    earlier = dict(data["workflow_runs"][1], id=101, conclusion="skipped")
    data["workflow_runs"].insert(0, earlier)
    data["jobs"]["101"] = {"jobs": [{"name": "Build", "conclusion": "skipped"}]}
    verdict = hoard_verdict(monkeypatch, data)
    assert verdict == ("refused", "run 101 (Docs) status=completed conclusion=skipped", []), verdict


@pytest.mark.parametrize("status,conclusion,state", [
    ("completed", "failure", "refused"), ("queued", None, "not_yet"), ("in_progress", None, "not_yet"),
])
def test_hoard_other_run(monkeypatch, status, conclusion, state):
    data = receipt_rig.hoard_pr()
    data["workflow_runs"].append(dict(data["workflow_runs"][1], id=102, status=status, conclusion=conclusion))
    verdict = hoard_verdict(monkeypatch, data)
    assert verdict == (state, f"run 102 (Docs) status={status} conclusion={conclusion}", []), verdict


@pytest.mark.parametrize("required", [SKILLS_REQUIRED, {SKILLS_YML: None}])
def test_expected_skips_exclude_required_paths(monkeypatch, tmp_path, required):
    scripts = receipt_rig.make(tmp_path)
    entry = dict(repo=URL_REPO, workflow="Skills CI", job=SUITE_3, event="pull_request")
    policy = scripts / PAGES_POLICY
    doc = json.loads(policy.read_bytes())
    doc["entries"].append(entry)
    policy.write_text(json.dumps(doc))
    direct = direct_checker(monkeypatch, scripts)
    runs, jobs = shape_1462(k={"name": "Skills CI"})
    fresh = direct.load_reader()
    skipped_reads(monkeypatch, fresh, runs[:1], jobs)
    verdict = direct.bound_runs_verdict(
        fresh, URL_REPO, 7, SHA, "roll/fixture", URL_REPO, required, {SKILLS_YML: "Skills CI"},
    )
    assert verdict == ("refused", f"run 101 (Skills CI) job {SUITE_3} conclusion=skipped", []), verdict


def test_expected_skips_neutral_and_missing(monkeypatch):
    runs, jobs = shape_1462(k_jobs=FULL, s_jobs=PATH_FILTERED)
    verdict, _ = direct_verdict(monkeypatch, runs, jobs)
    assert verdict == ("green", "", [(SKILLS_YML, 101, "Skills CI")]), verdict
    jobs[102]["jobs"].pop()
    verdict, _ = direct_verdict(monkeypatch, runs, jobs)
    assert verdict == ("refused", f"workflow run 102 required job {SUITE_3} is missing", []), verdict


@pytest.mark.parametrize("raw", [
    b"{", b"\xff", b"[]", b"{}", b'{"version":1,"entries":{}}', b'{"version":1,"entries":[null]}',
    b'{"version":1,"entries":[{}]}',
])
def test_expected_skips_bad_document(monkeypatch, tmp_path, raw):
    scripts = receipt_rig.make(tmp_path)
    (scripts / PAGES_POLICY).write_bytes(raw)
    verdict = hoard_verdict(monkeypatch, receipt_rig.hoard_pr(), scripts=scripts)
    assert verdict.state == "refused" and verdict.reason.startswith("expected_skips_invalid:"), verdict


@pytest.mark.parametrize("root,change", [
    ({"version": 2}, {}), ({"version": True}, {}), ({"version": 1.0}, {}), ({"extra": 1}, {}),
    ({}, {"path": DOCS_PATH}), ({}, {"repo": "other/repo/sub"}), ({}, {"event": "push"}),
    ({}, {"repo": "o/r*"}), ({}, {"event": "pull_request?"}), ({}, {"workflow": "Docs["}),
    *[({}, {"job": job}) for job in ("", 1, " job", "job ", "a\x7fb", "a\nb", "j*", "j?", "j[", "j]")],
])
def test_expected_skips_whole_policy(monkeypatch, tmp_path, root, change):
    scripts = receipt_rig.make(tmp_path)
    path = scripts / PAGES_POLICY
    doc = json.loads(path.read_bytes())
    doc.update(root)
    other = dict(doc["entries"][0], repo="other/repo")
    doc["entries"].append({**other, **change})
    path.write_text(json.dumps(doc))
    verdict = hoard_verdict(monkeypatch, receipt_rig.hoard_pr(), scripts=scripts)
    assert verdict.state == "refused" and verdict.reason.startswith("expected_skips_invalid:"), verdict


@pytest.mark.parametrize("kind", ["tuple", "key", "nested"])
def test_expected_skips_duplicate(monkeypatch, tmp_path, kind):
    scripts = receipt_rig.make(tmp_path)
    path = scripts / PAGES_POLICY
    doc = json.loads(path.read_bytes())
    if kind == "tuple":
        doc["entries"].append(doc["entries"][0])
    raw = json.dumps(doc)
    if kind == "key":
        raw = '{"version":1,' + raw[1:]
    elif kind == "nested":
        raw = raw.replace('"repo":', '"repo":"other/repo","repo":', 1)
    path.write_text(raw)
    verdict = hoard_verdict(monkeypatch, receipt_rig.hoard_pr(), scripts=scripts)
    assert verdict.state == "refused" and verdict.reason.startswith("expected_skips_invalid:"), verdict


@pytest.mark.parametrize("raw", [" \n", '{"version":1,"entries":[]}'])
def test_expected_skips_empty(monkeypatch, tmp_path, raw):
    scripts = receipt_rig.make(tmp_path)
    (scripts / PAGES_POLICY).write_text(raw)
    verdict = hoard_verdict(monkeypatch, receipt_rig.hoard_pr(), scripts=scripts)
    assert verdict.state == "refused" and verdict.reason.startswith("expected_skips_empty:"), verdict


def test_expected_skips_unreadable(monkeypatch, tmp_path):
    scripts = receipt_rig.make(tmp_path)
    path = scripts / PAGES_POLICY
    path.rename(tmp_path / path.name)
    path.mkdir()  # a real read OSError even under a privileged test runner
    verdict = hoard_verdict(monkeypatch, receipt_rig.hoard_pr(), scripts=scripts)
    assert verdict.state == "refused" and verdict.reason.startswith("expected_skips_unreadable:"), verdict


def test_expected_skips_missing_in_copied_checker(monkeypatch, tmp_path):
    scripts = receipt_rig.make(tmp_path)
    policy = scripts / PAGES_POLICY
    direct = direct_checker(monkeypatch, scripts)
    runs, jobs = shape_1462()
    for missing in (False, True):
        if missing:
            policy.rename(tmp_path / policy.name)
            monkeypatch.chdir(tmp_path)
        fresh = direct.load_reader()
        skipped_reads(monkeypatch, fresh, runs, jobs)
        verdict = direct.bound_runs_verdict(
            fresh, URL_REPO, 7, SHA, "roll/fixture", URL_REPO, SKILLS_REQUIRED, {SKILLS_YML: "Skills CI"},
        )
        if missing:
            assert verdict.state == "refused" and verdict.reason.startswith("expected_skips_unreadable:"), verdict
        else:
            assert verdict.state == "green", verdict


def test_direct_path_a_later_full_success_supersedes_the_path_filtered_run(monkeypatch, capsys):
    """PR 1462's shape on the direct path: K (101) is dropped and named, S (102) is judged and passes."""
    runs, jobs = shape_1462()
    verdict, reads = direct_verdict(monkeypatch, runs, jobs)
    assert verdict == ("green", "", [(SKILLS_YML, 102, "Skills CI")]), verdict
    assert skipped_line(101, 102, SKILLS_YML, SHA) in capsys.readouterr().err.splitlines()
    # K's jobs are read once, by superseded_skipped, and never judged; S's
    # twice, by superseded_skipped and by the judging loop.
    assert reads.count(jobs_endpoint(101)) == 1
    assert reads.count(jobs_endpoint(102)) == 2


def test_direct_path_a_superseding_run_that_fails_its_own_judgment_refuses_by_its_id(monkeypatch, capsys):
    """K (101) is dropped; S (102), every job green, refuses on its own skipped admitting step."""
    runs, jobs = shape_1462(s_jobs=SKIPPED_ADMISSION)
    verdict, _ = direct_verdict(monkeypatch, runs, jobs)
    assert verdict == (
        "refused", f"run 102 ({SKILLS_YML}) job {LINTS} step {ADMISSION_STEP!r} conclusion=skipped", [],
    ), verdict
    assert skipped_line(101, 102, SKILLS_YML, SHA) in capsys.readouterr().err.splitlines()


CI_PATH_FILTERED = [{"name": "test", "conclusion": "success"}, {"name": "other", "conclusion": "skipped"}]
CI_FULL = [{"name": "test", "conclusion": "success"}, {"name": "other", "conclusion": "success"}]


def test_direct_path_merge_pr_drops_a_path_filtered_run_a_later_full_success_supersedes_unchecked_head(rig):
    """Through merge_pr_runs.py: CI run 101 skipped a job, CI run 102 ran both; the head merges."""
    head = ci_head(rig)
    served_runs(rig, head, [
        (101, CI_YML, "2026-10-25T10:01:00Z", "completed", "success"),
        (102, CI_YML, "2026-10-25T10:02:00Z", "completed", "success"),
    ])
    (rig.dir / "jobs-101.json").write_text(json.dumps(CI_PATH_FILTERED))
    (rig.dir / "jobs-102.json").write_text(json.dumps(CI_FULL))
    result = run_ci_head(rig, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert skipped_line(101, 102, CI_YML, head) in result.stderr.splitlines(), result.stdout


def test_direct_path_merge_pr_judges_a_path_filtered_run_alone_unchecked_head(rig):
    """The control: without the later full success, run 101's skipped job refuses by name."""
    head = ci_head(rig)
    served_runs(rig, head, [(101, CI_YML, "2026-10-25T10:01:00Z", "completed", "success")])
    (rig.dir / "jobs-101.json").write_text(json.dumps(CI_PATH_FILTERED))
    result = run_ci_head(rig, head)
    unchecked(result, rig, "run 101 (CI) job other conclusion=skipped")
    assert "superseded:" not in result.stderr


def chain_runs(s2_jobs=FULL):
    """C (101, cancelled, alive when S was created), S (102, success, its long job skipped), S2 (103)."""
    runs = [
        run(101, path=SKILLS_YML, created="2026-10-25T10:01:00Z", conclusion="cancelled",
            updated_at="2026-10-25T10:02:20Z"),
        run(102, path=SKILLS_YML, created="2026-10-25T10:02:00Z"),
        run(103, path=SKILLS_YML, created="2026-10-25T10:03:00Z"),
    ]
    return runs, {101: jobs_page(PATH_FILTERED), 102: jobs_page(PATH_FILTERED), 103: jobs_page(s2_jobs)}


def judge_chain(reader):
    reader.post_ready_runs_green(
        URL_REPO, 7, SHA, SKILLS_REQUIRED, {SKILLS_YML: "Skills CI"}, head_branch="roll/fixture",
    )


def test_condition_e_a_supersession_chain_drops_c_and_s_and_judges_s2(monkeypatch, reader, capsys):
    """Today's behaviour: S supersedes C, S2 supersedes S; C and S are dropped, only S2 is judged."""
    runs, jobs = chain_runs()
    reads = skipped_reads(monkeypatch, reader, runs, jobs)
    judge_chain(reader)
    err = capsys.readouterr().err.splitlines()
    assert superseded_line(101, 102, SKILLS_YML, SHA) in err, err
    assert skipped_line(102, 103, SKILLS_YML, SHA) in err, err
    # C's jobs are never read; S's once, by superseded_skipped, so S is never
    # judged; S2's twice: it is judged.
    assert reads.count(jobs_endpoint(101)) == 0
    assert reads.count(jobs_endpoint(102)) == 1
    assert reads.count(jobs_endpoint(103)) == 2
    assert len(pulls_reads(reads)) == 1


def test_condition_e_a_supersession_chain_whose_last_run_fails_its_own_judgment_refuses_by_its_id(
    monkeypatch, reader, capsys
):
    """S2 (103), every job green, refuses on its own skipped admitting step; C and S stay dropped."""
    runs, jobs = chain_runs(s2_jobs=SKIPPED_ADMISSION)
    skipped_reads(monkeypatch, reader, runs, jobs)
    with pytest.raises(reader.Refusal) as raised:
        judge_chain(reader)
    assert str(raised.value) == "unrelated_update_refused: e " + admission_reason(103), str(raised.value)
    err = capsys.readouterr().err.splitlines()
    assert superseded_line(101, 102, SKILLS_YML, SHA) in err, err
    assert skipped_line(102, 103, SKILLS_YML, SHA) in err, err


# Clause 0 through merge-pr's unrelated-update fallback, end to end.


def served_1462(rig, head, s_jobs=FULL, runs=None):
    """PR 1462's two Skills CI runs on `head`, each with its own job list."""
    served_runs(rig, head, runs or [
        (101, SKILLS_YML, "2026-10-25T10:01:00Z", "completed", "success"),
        (102, SKILLS_YML, "2026-10-25T10:02:00Z", "completed", "success"),
    ])
    (rig.dir / "jobs-101.json").write_text(json.dumps(PATH_FILTERED))
    (rig.dir / "jobs-102.json").write_text(json.dumps(s_jobs))


def test_the_unrelated_fallback_accepts_the_1462_shape(rig):
    """The fallback reads the head branch, proves it, and drops the path-filtered run."""
    repo, approved, head = unrelated_history(rig)
    served_1462(rig, head)
    result = unrelated_after_update(rig, repo, approved, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert_unsuffixed(result)
    assert skipped_line(101, 102, SKILLS_YML, head) in result.stderr.splitlines(), result.stdout
    assert "supersession unbound:" not in result.stderr


def test_the_unrelated_fallback_without_a_full_success_still_refuses_the_1462_run(rig):
    """The control: the later run skipped a job too, so the path-filtered run is judged and refuses."""
    repo, approved, head = unrelated_history(rig)
    served_1462(rig, head, s_jobs=PATH_FILTERED)
    result = unrelated_after_update(rig, repo, approved, head)
    verb_refused(result.gate, "receipt_stale_head")
    assert (
        "unrelated_update_refused: e workflow run 101 job skills test suites (3) conclusion='skipped'"
        in result.stdout.splitlines()
    ), result.stdout
    assert "superseded:" not in result.stderr


def test_the_unrelated_fallback_with_an_unproved_head_branch_judges_the_1462_run(rig):
    """Another pull request open on the branch: the binding is unproved and nothing is dropped.

    The path-filtered run is judged: a cheap-tier run, neutral, and the full run certifies.
    """
    repo, approved, head = unrelated_history(rig)
    served_1462(rig, head)
    (rig.dir / "pulls.json").write_text(json.dumps([sibling(number=91)]))
    result = unrelated_after_update(rig, repo, approved, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(accepted_line(approved, head))
    assert unproved_line("pull request #91 also open on head branch roll/fixture") in result.stderr.splitlines()
    assert "superseded:" not in result.stderr


# The fallback's identity read (every read after merge-pr's own), failed four ways.
UNREADABLE_IDENTITY = [
    ("not json", None, "the identity read is not JSON"),
    (json.dumps({"errors": [{"message": "x"}], "data": None}), None, "the identity read returned errors"),
    (json.dumps({"data": {"repository": {"pullRequest": None}}}), None, "the identity read names no headRefName"),
    (json.dumps({"data": {"repository": {"pullRequest": {"headRefName": ""}}}}), None, "headRefName is ''"),
    (None, "1", None),
]


def unreadable_identity(rig, served, status):
    # The run check's own binding read has happened: the proof's read is the second.
    (rig.dir / "identity-reads.log").write_text("read\n")
    if served is not None:
        (rig.dir / "identity2.json").write_text(served)
    if status is not None:
        (rig.dir / "identity2.status").write_text(status)


@pytest.mark.parametrize("served,status,problem", UNREADABLE_IDENTITY,
                         ids=["not-json", "errors", "no-pull-request", "empty-branch", "exit-1"])
def test_the_unrelated_fallback_with_an_unreadable_head_branch_judges_the_1462_run(rig, served, status, problem):
    """A failed head-branch read binds nothing, and stderr names why. The path-filtered run is
    judged: a cheap-tier run, neutral, and the full run certifies."""
    repo, approved, head = unrelated_history(rig)
    served_1462(rig, head)
    unreadable_identity(rig, served, status)
    result = unrelated_after_update(rig, repo, approved, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    lines = result.stderr.splitlines()
    unbound = [line for line in lines if line.startswith("supersession unbound: ")]
    assert unbound, result.stdout
    if problem is not None:
        assert unbound[0] == unbound_line(problem), result.stdout
    else:
        assert unbound[0].startswith(unbound_line("the identity read failed: ")[:60]), result.stdout
    assert "superseded:" not in result.stderr


@pytest.mark.parametrize("served,status,problem", UNREADABLE_IDENTITY,
                         ids=["not-json", "errors", "no-pull-request", "empty-branch", "exit-1"])
def test_the_unrelated_fallback_with_an_unreadable_head_branch_still_passes_a_green_head(rig, served, status, problem):
    """The read never refuses: a head with no supersession candidate passes exactly as before."""
    repo, approved, head = unrelated_history(rig)
    unreadable_identity(rig, served, status)
    result = unrelated_after_update(rig, repo, approved, head)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_fallback_eligible(result.gate)
    assert result.stdout.startswith(f'ok unrelated approved={approved} head={head} conditions=a,b,c,d,e '), result.stdout
    assert_unsuffixed(result)
    assert any(line.startswith("supersession unbound: ") for line in result.stderr.splitlines()), result.stderr


# DESIGN-RECEIPT-STORE1: a `--diff` design receipt (pr null, in a
# diff-<lane>-r<N> directory directly under the store, or its -adjudicated or
# -reparsed sibling) sits in the pull request's store and is skipped, never
# counted. Every other receipt naming no pull request refuses receipt_wrong_pr.


def test_a_diff_design_receipt_beside_both_families_receipts_merges(rig):
    rig.both()
    rig.write("diff-sol-r1/review-run.json", receipt("sol", SOL, pr=None, bugs=2, verdict="changes_requested"))
    result = merge_verb(rig)
    assert result.returncode == 0, (result.stdout, result.stderr)


@pytest.mark.parametrize("name", ["diff-R1-sol-r1", "diff-R.1-claude-empirical-r2"])
def test_a_row_keyed_diff_design_receipt_beside_both_families_receipts_merges(rig, name):
    """REVIEW-DIFF-RECEIPT-ROWKEY1 bar 3: a design pass `review run --diff --row`
    files under diff-<ROW>-<lane>-r<N> is skipped like a legacy one, so the pull
    request's receipts of both families merge, their bytes untouched. Mutation:
    DIFF_DIRECTORY accepts only the legacy diff-<lane>-r<N> (receipt_wrong_pr)."""
    rig.write("pr-7-claude-empirical-r1/review-run.json", receipt("claude-empirical", "claude-sonnet-5-6"))
    rig.write("pr-7-sol-r1/review-run.json", receipt("sol", "gpt-5.6-sol"))
    pr_receipts = {path: path.read_bytes() for path in sorted(rig.store.glob("pr-*/review-run.json"))}
    assert len(pr_receipts) == 2
    rig.write(f"{name}/review-run.json", receipt("sol", SOL, pr=None, bugs=2, verdict="changes_requested"))
    result = merge_verb(rig)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert {path: path.read_bytes() for path in sorted(rig.store.glob("pr-*/review-run.json"))} == pr_receipts


@pytest.mark.parametrize("gate", ["ready", "merge"])
def test_a_settled_design_sibling_beside_pr_receipts_passes_both_gates(rig, gate):
    """T7: a design-row settled sibling is unrelated to PR 7, even on its head."""
    rig.write("pr-7-claude-empirical-r1/review-run.json", receipt("claude-empirical", SONNET))
    rig.write("pr-7-sol-r1/review-run.json", receipt("sol", SOL))
    name = "diff-R1-sol-r2"
    design_fields = {"pr": None, "pr_repo": None, "design_row": "R1"}
    rig.write("diff-R1-sol-r1/review-run.json",
              rubric(GPT, [SETTLE_A, SETTLE_H], head=OTHER, **design_fields))
    design = settle_round_two([SETTLE_A], [SETTLE_H], **design_fields)
    rig.write(f"{name}/review-run.json", design)
    rig.write(f"{name}-settled/review-run.json", settle_sibling(name, design, resolved=[SETTLE_H]))
    if gate == "ready":
        result = ready_cli(rig)
        assert (result.returncode, result.stdout.decode()) == (
            0, f"ok ready head={SHA} families=claude,gpt\n",
        ), (result.stdout, result.stderr)
    else:
        result = merge_verb(rig)
        assert result.returncode == 0, (result.stdout, result.stderr)


def test_only_diff_design_receipts_at_the_head_never_count_for_either_family(rig):
    rig.write("diff-sol-r1/review-run.json", receipt("sol", SOL, pr=None))
    rig.write("diff-claude-empirical-r1/review-run.json", receipt("claude-empirical", SONNET, pr=None))
    result = merge_verb(rig)
    verb_refused(result, "receipt_missing: no receipt for pr 7 under ")
    assert "(skipped 2 other-PR receipt(s))" in result.stdout, result.stdout


def test_a_diff_design_receipt_and_its_reparse_beside_both_families_receipts_merge(rig):
    rig.both()
    original = dict(receipt("sol", SOL, pr=None), result_sha256="a" * 64)
    rig.write("diff-sol-r1/review-run.json", original)
    data = (rig.store / "diff-sol-r1" / "review-run.json").read_bytes()
    reparse = dict(
        original,
        cells={"block": 0, "harden": 0, "nit": 0},
        findings=[],
        reparsed_from={"receipt": "diff-sol-r1/review-run.json", "sha256": hashlib.sha256(data).hexdigest()},
        reparsed_adapter_sha256="b" * 64,
    )
    rig.write("diff-sol-r1-reparsed/review-run.json", reparse)
    result = merge_verb(rig)
    assert result.returncode == 0, (result.stdout, result.stderr)


@pytest.mark.parametrize("name", [
    "diff-sol-r1/nested",
    "diff-mystery-r1",
    "diff-sol-r0",
    "diff-sol-r01",
    "diff-sol",
    "diff-sol-r1-reparsed-x",
    "diff-sol-r1x",
    "Diff-sol-r1",
    "xdiff-sol-r1",
    "diff--r1",
    "pr-7-sol-r1",
    "sol",
    "diff-R1-r1",
    "diff-R1-mystery-r1",
    "diff--sol-r1",
    "diff-.x-sol-r1",
])
def test_a_null_pr_receipt_outside_a_diff_directory_refuses_wrong_pr(rig, name):
    rig.both()
    rig.write(f"{name}/review-run.json", receipt("sol", SOL, pr=None))
    verb_refused(merge_verb(rig), "receipt_wrong_pr")


@pytest.mark.parametrize("pr", ["missing", "", 0, "null", "None", False])
def test_a_diff_directory_receipt_whose_pr_is_not_null_refuses_wrong_pr(rig, pr):
    rig.both()
    doc = receipt("sol", SOL, pr=pr)
    if pr == "missing":
        del doc["pr"]
    rig.write("diff-sol-r1/review-run.json", doc)
    verb_refused(merge_verb(rig), "receipt_wrong_pr")


def test_a_null_pr_receipt_at_the_store_root_refuses_wrong_pr(rig):
    rig.both()
    rig.write("review-run.json", receipt("sol", SOL, pr=None))
    verb_refused(merge_verb(rig), "receipt_wrong_pr")


@pytest.mark.parametrize("relative", [
    "diff-sol-r1/review-run.json",
    "diff-sol-r12/review-run.json",
    "diff-claude-empirical-r1/review-run.json",
    "diff-codex-r3/review-run.json",
    "diff-sol-r1-adjudicated/review-run.json",
    "diff-sol-r1-reparsed/review-run.json",
    "diff-sol-r1-settled/review-run.json",
    "diff-R1-sol-r1/review-run.json",
    "diff-R.1-claude-empirical-r2/review-run.json",
    "diff-sol-sol-r1/review-run.json",
    "diff-R1-sol-r1-adjudicated/review-run.json",
    "diff-R1-sol-r1-reparsed/review-run.json",
    "diff-R1-sol-r1-settled/review-run.json",
])
def test_diff_receipt_accepts_each_runner_diff_directory(reader, relative):
    assert reader.diff_receipt(None, relative) is True


@pytest.mark.parametrize("value,relative", [
    (7, "diff-sol-r1/review-run.json"),
    ("", "diff-sol-r1/review-run.json"),
    (0, "diff-sol-r1/review-run.json"),
    (False, "diff-sol-r1/review-run.json"),
    (None, "diff-sol-r1-settled-x/review-run.json"),
    (None, "diff-sol-r1-adjudicated-reparsed/review-run.json"),
    (None, "diff-sol-r1 /review-run.json"),
    (None, "diff-SOL-r1/review-run.json"),
    (None, "diff-sol-r1/nested/review-run.json"),
    (None, "review-run.json"),
    (None, "pr-7-diff-sol-r1/review-run.json"),
    (None, "diff-claude-r1/review-run.json"),
    (7, "diff-R1-sol-r1/review-run.json"),
    (None, "diff-R1-r1/review-run.json"),
    (None, "diff-R1-mystery-r1/review-run.json"),
    (None, "diff--sol-r1/review-run.json"),
    (None, "diff-.x-sol-r1/review-run.json"),
    (None, "diff-R1-sol-r1-settled-x/review-run.json"),
    (None, "diff-R1-sol-r1/nested/review-run.json"),
])
def test_diff_receipt_refuses_every_near_miss(reader, value, relative):
    assert reader.diff_receipt(value, relative) is False


@pytest.mark.parametrize("which", ["_target_receipts", "_divergence_receipts"])
def test_the_fallback_and_divergence_readers_skip_a_diff_design_receipt(rig, reader, which):
    """The two other readers of the store skip a --diff receipt as current_receipts does."""
    rig.both()
    rig.write("diff-sol-r1/review-run.json", receipt("sol", SOL, pr=None, bugs=2, verdict="changes_requested"))
    read = getattr(reader, which)(str(rig.store), 7, URL_REPO)
    assert "diff-sol-r1" not in repr(read)
    assert "'claude-empirical'" in repr(read) and "'sol'" in repr(read)


@pytest.mark.parametrize("which", ["_target_receipts", "_divergence_receipts"])
def test_the_fallback_and_divergence_readers_still_refuse_a_null_pr_outside_a_diff_directory_wrong_pr(
        rig, reader, which):
    rig.both()
    rig.write("pr-12-sol-r1/review-run.json", receipt("sol", SOL, pr=None))
    with pytest.raises(reader.Refusal, match="receipt_wrong_pr: "):
        getattr(reader, which)(str(rig.store), 7, URL_REPO)


# MERGE-PR-REVIEWED-HEAD-BINDING1: before its merge call, merge-pr.sh appends
# the final gate's approval to <store>/reviewed-heads.log under a fresh
# attempt id, and the merge call's squash body is that id's one trailer line.
# The reader (scripts/tests/test_reviewed_head.py holds its own cases) reads
# the merged pull request back from the gh stub.

def record_line(attempt, head=SHA, approved=SHA, path="direct", pr=7) -> str:
    return "reviewed-head v1 attempt=%s repo=%s pr=%s head=%s approved=%s path=%s\n" % (
        attempt, URL_REPO, pr, head, approved, path)


def reviewed_head(rig, url=URL):
    """`review_receipts.py reviewed-head` on the rig's store, as an independent reader runs it."""
    _, env = rig.command(url=url)
    return subprocess.run(
        [sys.executable, "-I", str(rig.script.parent / "review_receipts.py"), "reviewed-head", str(rig.store), url],
        env=env, capture_output=True, text=True, cwd=rig.dir,
    )


def reviewed_ok(attempt, approved, path, head=SHA) -> str:
    return "ok reviewed_head repo=%s pr=7 head=%s approved=%s path=%s attempt=%s merge_commit=%s" % (
        URL_REPO, head, approved, path, attempt, "d" * 40)


def seed_log(rig, data: bytes):
    log = reviewed_log(rig.store)
    log.write_bytes(data)
    log.chmod(0o600)


def test_record_write_failure_refuses_before_merge(rig):
    """A8: a record that cannot be written refuses by name and writes nothing."""
    os.chmod(rig.store, 0o500)
    try:
        result = record_verb(rig)
    finally:
        os.chmod(rig.store, 0o755)
    verb_refused(result, "reviewed_head_log_unwritable: ")
    assert not os.path.lexists(reviewed_log(rig.store))


def test_crash_mid_write(rig):
    """E2: a torn record left by a crash; the next record starts its own line and the reader finds it."""
    seed_log(rig, b"reviewed-head v1 attempt=")
    verb_ok(record_verb(rig))
    attempt, = attempts(rig.store)
    assert reviewed_log(rig.store).read_text() == "reviewed-head v1 attempt=\n" + record_line(attempt)
    (rig.dir / "merged").write_text("1")
    (rig.dir / "merge-body").write_text("Merge-Attempt: " + attempt)
    read = reviewed_head(rig)
    assert read.stdout.splitlines() == [reviewed_ok(attempt, SHA, "direct")], read


def test_crash_after_fsync_before_call(rig):
    """E3: a record fsynced by a run that died before its call is an orphan; the next uses a fresh id."""
    orphan = "e" * 32
    seed_log(rig, record_line(orphan).encode())
    verb_ok(record_verb(rig))
    first, second = attempts(rig.store)
    assert first == orphan and second != orphan
    (rig.dir / "merged").write_text("1")
    (rig.dir / "merge-body").write_text("Merge-Attempt: " + second)
    assert reviewed_head(rig).stdout.splitlines() == [reviewed_ok(second, SHA, "direct")]


def merged_before_rerun(rig):
    """GitHub merged attempt N1 (approved A1) before the run could confirm it; an orphan N0 sits after N1."""
    rig.both()
    n1, n0, a1 = "a" * 32, "e" * 32, "2a" * 20
    seed_log(rig, (record_line(n1, approved=a1, path="unrelated") + record_line(n0)).encode())
    rig.set_pr(state="MERGED")
    (rig.dir / "merged").write_text("1")
    (rig.dir / "merge-body").write_text("Merge-Attempt: " + n1)
    return n1, a1


def test_failed_call_that_merged_then_retry_refused(rig):
    """D3: run 1's call exited 1 but GitHub merged it with N1; run 2 refuses pr_not_open, and N1 counts."""
    n1, a1 = merged_before_rerun(rig)
    before = reviewed_log(rig.store).read_bytes()
    verb_refused(merge_verb(rig), "pr_not_open: state=MERGED")
    assert reviewed_log(rig.store).read_bytes() == before
    assert reviewed_head(rig).stdout.splitlines() == [reviewed_ok(n1, a1, "unrelated")]


def test_crash_during_call_github_merged(rig):
    """E4: the run died during a call GitHub carried out; the gate refuses a rerun and N1 counts."""
    n1, a1 = merged_before_rerun(rig)
    before = reviewed_log(rig.store).read_bytes()
    result = merge_verb(rig)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert reviewed_log(rig.store).read_bytes() == before
    read = reviewed_head(rig)
    assert read.returncode == 0, (read.stdout, read.stderr)
    assert read.stdout.splitlines() == [reviewed_ok(n1, a1, "unrelated")]


def test_failed_fallback_then_exact_head_retry(rig):
    """D2: an unrelated-path record (A1) whose merge call failed, then a direct record at S.
    Both records name S; GitHub's merge commit names the second id, so the reader returns S."""
    approved, head = "2a" * 20, SHA
    verb_ok(record_verb(rig, approved=approved, path="unrelated"))
    verb_ok(record_verb(rig))
    (n1, _, _, head1, approved1, path1), (n2, _, _, head2, approved2, path2) = records(rig.store)
    assert (head1, approved1, path1) == (head, approved, "unrelated")
    assert (head2, approved2, path2) == (head, head, "direct")
    (rig.dir / "merged").write_text("1")
    (rig.dir / "merge-body").write_text("Merge-Attempt: " + n2)
    assert reviewed_head(rig).stdout.splitlines() == [reviewed_ok(n2, head, "direct", head=head)]


def test_store_holding_log_passes_the_merge_gate(rig):
    """H5 (gate leg): a store whose log holds a record and a torn tail passes the store check and the gate."""
    rig.both()
    before = set(os.listdir(rig.store))
    verb_ok(record_verb(rig))
    made, = set(os.listdir(rig.store)) - before
    with open(rig.store / made, "ab") as handle:
        handle.write(b"reviewed-head v1 attempt=")
    verb_ok(store_verb(rig))
    verb_ok(merge_verb(rig))


# ---------------------------------------------------------------------------
# The delta carry (REVIEW-GATE-DOCS-DELTA1, TOC1): a GPT-family approval at A
# carries across a fix chain that touched a path it reviewed only when the
# chain is docs-only or test-only, both families cleanly approved A and a
# Claude-family round 2 cleanly approved H (review_receipts.py's docstring,
# clauses 1-9). Every other case keeps the LBR1 refusal, with a suffix naming
# the clause that failed.

DELTA_DOC = "docs/guide.md"
DELTA_TEST = "tests/test_app.py"
DELTA_TEST_TEXT = "def test_app():\n    assert True\n"
# What A reviews beside src/app.py: a doc and a test module.
DELTA_REVIEWED = {DELTA_DOC: "guide\n", DELTA_TEST: DELTA_TEST_TEXT}
DOCS_FIX = {DELTA_DOC: "guide, fixed\n"}
TESTS_FIX = {DELTA_TEST: "def test_app():\n    assert 1 == 1\n"}


def delta_write(repo, files):
    """Write `files` into the checkout: text, None (removed), ("link", target) or ("gitlink", oid)."""
    for relative, value in files.items():
        path = repo / relative
        if value is None:
            repo_git(repo, "rm", "-q", relative)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(value, tuple) and value[0] == "link":
            if path.is_symlink() or path.exists():
                path.unlink()
            os.symlink(value[1], path)
        elif isinstance(value, tuple) and value[0] == "gitlink":
            # An unpopulated submodule: an empty directory at a 160000 entry.
            path.mkdir(exist_ok=True)
            repo_git(repo, "update-index", "--add", "--cacheinfo", f"160000,{value[1]},{relative}")
        else:
            path.write_text(value)


def pr_paths(repo, commit):
    """The pull request's files at `commit`: its name set from the merge base with main."""
    base = repo_git(repo, "merge-base", "main", commit)
    names = repo_git(repo, "diff", "--no-renames", "--name-only", base, commit).splitlines()
    return [[name, None] for name in sorted(names)]


def delta_carry_history(
    rig, fixes, *, reviewed=None, base_files=None, base_after=None, update=False, side=None
):
    """main, then A (src/app.py plus `reviewed`) and one commit per fix in `fixes`, H the last.

    `base_files` land on main before the pull request branches, `base_after`
    on main after it (the base the gate binds), `side` on an off-chain
    branch from A, and `update` merges a clean main update after H. Returns
    (repo, A, the fix commits, the side commit or None, the merge head).
    """
    repo, target, _ = new_unrelated_repo(rig, "line1\nline2\nline3\n", path="src/app.py")
    if base_files:
        delta_write(repo, base_files)
        commit_all(repo, "base files")
        repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "-c", "pr")
    target.write_text("line1-reviewed\nline2\nline3\n")
    delta_write(repo, DELTA_REVIEWED if reviewed is None else reviewed)
    approved = commit_all(repo, "reviewed pull request")
    fixed = []
    for number, fix in enumerate(fixes):
        delta_write(repo, fix)
        fixed.append(commit_all(repo, f"fix {number}"))
    repo_git(repo, "push", "-u", "origin", "pr")
    off_chain = None
    if side is not None:
        repo_git(repo, "switch", "-c", "side", approved)
        delta_write(repo, side)
        off_chain = commit_all(repo, "side")
        repo_git(repo, "push", "origin", "side")
        repo_git(repo, "switch", "pr")
    if base_after:
        repo_git(repo, "switch", "main")
        delta_write(repo, base_after)
        commit_all(repo, "advance main")
        repo_git(repo, "push", "origin", "main")
        repo_git(repo, "switch", "pr")
    head = advance_unrelated_history(repo) if update else fixed[-1]
    return repo, approved, fixed, off_chain, head


def delta_receipts(
    rig, repo, approved, rereviewed, *, claude=None, sol=None, rereview=None, tier="code",
    claude_model=SONNET, rereview_lane="claude-empirical", claude_round=1, rereview_round=2,
):
    """Claude and Sol at A (round `claude_round` and 1), and the round-2 re-review at H."""
    at_approved = pr_paths(repo, approved)
    at_head = pr_paths(repo, rereviewed)
    rig.set_files(at_head)
    ci9_receipt(
        rig, "claude-empirical", claude_model, approved, claude_round, files=at_approved,
        review_tier=tier, name=f"claude-r{claude_round}/review-run.json", **(claude or {}),
    )
    ci9_receipt(
        rig, "sol", SOL, approved, 1, files=at_approved, review_tier=tier,
        name="pr-7-sol-r1/review-run.json", **(sol or {}),
    )
    if rereview_lane == "claude-empirical":
        ci9_receipt(
            rig, "claude-empirical", claude_model, rereviewed, rereview_round, files=at_head,
            review_tier=tier, name=f"claude-r{rereview_round}/review-run.json", **(rereview or {}),
        )
    else:
        ci9_receipt(
            rig, "sol", SOL, rereviewed, 2, files=at_head, review_tier=tier,
            name="pr-7-sol-r2/review-run.json", **(rereview or {}),
        )


def assert_delta_accepted(result, rig, kind, approved, rereviewed, head):
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.startswith(accepted_line(rereviewed, head)), result.stdout
    assert result.stdout.endswith(f" carry_delta={kind} carried={approved}\n"), result.stdout
    assert_fallback_eligible(result.gate)


def assert_delta_withheld(result, rig, clause, path=DELTA_DOC):
    verb_refused(
        result,
        f"receipt_carry_forward_reviewed_file_touched: {path} (carry_delta withheld: clause {clause}: ",
    )
    assert "carry_delta=" not in result.stdout


@pytest.mark.parametrize(
    ("fix", "kind", "update"),
    [
        pytest.param(DOCS_FIX, "docs", False, id="docs"),
        pytest.param(TESTS_FIX, "tests", False, id="tests"),
        pytest.param(DOCS_FIX, "docs", True, id="docs-then-main-update"),
        pytest.param(TESTS_FIX, "tests", True, id="tests-then-main-update"),
    ],
)
def test_delta_carry_accepts_a_docs_or_test_fix_chain_and_logs_it(rig, fix, kind, update):
    """Clause 7: a docs-only (diff_tier docs) or test-only delta carries the Sol approval at A."""
    repo, approved, fixed, _, head = delta_carry_history(rig, [fix], update=update)
    delta_receipts(rig, repo, approved, fixed[-1])

    result = run_carry_forward(rig, repo, head)

    assert_delta_accepted(result, rig, kind, approved, fixed[-1], head)


def test_delta_carry_accepts_a_chain_of_docs_fixes(rig):
    repo, approved, fixed, _, head = delta_carry_history(rig, [DOCS_FIX, {"docs/other.md": "more\n"}])
    delta_receipts(rig, repo, approved, head)

    result = run_carry_forward(rig, repo, head)

    assert_delta_accepted(result, rig, "docs", approved, head, head)


def test_delta_carry_clause_1_never_carries_a_claude_approval_to_a_sol_rereview(rig):
    repo, approved, fixed, _, head = delta_carry_history(rig, [DOCS_FIX])
    delta_receipts(rig, repo, approved, head, rereview_lane="sol")

    result = run_carry_forward(rig, repo, head)

    assert_delta_withheld(result, rig, 1)


def test_delta_carry_clause_2_needs_a_round_2_rereview(rig):
    """A round-1 re-review at H (after a round 0 at A) is no carry head at all."""
    repo, approved, fixed, _, head = delta_carry_history(rig, [DOCS_FIX], update=True)
    delta_receipts(rig, repo, approved, fixed[-1], claude_round=0, rereview_round=1)

    result = run_carry_forward(rig, repo, head)

    verb_refused(result.gate, "receipt_stale_head")
    assert "carry_delta=" not in result.stdout + result.stderr


def test_delta_carry_clause_3_refuses_an_approval_rebased_off_the_chain(rig):
    """Both families approved a commit a force push rewrote: no carry candidate exists."""
    repo, target, base = new_unrelated_repo(rig, "line1\nline2\nline3\n", path="src/app.py")
    repo_git(repo, "switch", "-c", "pr")
    target.write_text("line1-reviewed\nline2\nline3\n")
    delta_write(repo, DELTA_REVIEWED)
    rewritten = commit_all(repo, "reviewed pull request")
    repo_git(repo, "push", "-u", "origin", "pr")
    repo_git(repo, "switch", "-c", "rebased", base)
    target.write_text("line1-reviewed\nline2\nline3\n")
    delta_write(repo, DELTA_REVIEWED)
    commit_all(repo, "reviewed pull request, rebased")
    delta_write(repo, DOCS_FIX)
    head = commit_all(repo, "fix")
    repo_git(repo, "push", "--force", "origin", "HEAD:pr")
    delta_receipts(rig, repo, rewritten, head)

    result = run_carry_forward(rig, repo, head)

    verb_refused(result.gate, "receipt_one_family_only")
    assert APPROVED_HEAD_MISSING in result.stdout.splitlines(), result.stdout


@pytest.mark.parametrize(
    ("first_parent", "approved"),
    [
        pytest.param(["h" * 40, "m" * 40], "a" * 40, id="A-off-chain"),
        pytest.param(["h" * 40, "m" * 40], "h" * 40, id="A-is-H"),
    ],
)
def test_delta_carry_clause_3_checks_the_chain_positions_itself(reader, monkeypatch, first_parent, approved):
    """The receipt check refuses A and the previous-round head off H's chain or not older than H."""
    monkeypatch.setattr(reader, "_clean_approval", lambda *args: True)
    head = "h" * 40

    def entry(path, family, lane, reviewed, round_number):
        return {
            "path": path, "family": family, "lane": lane, "lane_present": True,
            "doc": {"reviewed_head": reviewed, "round": round_number, "round_order": "enforced"},
        }

    claude_a = entry("claude-r1", "claude", "claude-empirical", approved, 1)
    sol_a = entry("sol-r1", "gpt", "sol", approved, 1)
    claude_h = entry("claude-r2", "claude", "claude-empirical", head, 2)
    with pytest.raises(reader.CarryWithheld) as raised:
        reader.carry_delta_receipt_check(
            claude_h, sol_a, (["src/app.py"], digest(["src/app.py"])),
            [claude_a, sol_a, claude_h], first_parent, head, ["src/app.py"],
        )
    assert raised.value.clause == "3", str(raised.value)


def carry_entry(path, family, lane, reviewed, round_number):
    """A receipt as the carry reads it: enforced round order, `reviewed` its head."""
    return {
        "path": path, "family": family, "lane": lane, "lane_present": True,
        "doc": {"reviewed_head": reviewed, "round": round_number, "round_order": "enforced"},
    }


@pytest.mark.parametrize(
    ("first_parent", "approved", "previous_head"),
    [
        # A not older than H, the previous-round head older: only A's comparison refuses.
        pytest.param(["h" * 40, "m" * 40], "h" * 40, "m" * 40, id="A-is-H"),
        pytest.param(["n" * 40, "h" * 40, "m" * 40], "n" * 40, "m" * 40, id="A-newer-than-H"),
        # The previous-round head not older than H, A older: only its comparison refuses.
        pytest.param(["h" * 40, "m" * 40], "m" * 40, "h" * 40, id="previous-head-is-H"),
        pytest.param(["n" * 40, "h" * 40, "m" * 40], "m" * 40, "n" * 40, id="previous-head-newer-than-H"),
    ],
)
def test_delta_carry_clause_3_checks_a_and_the_previous_head_each_against_h(
    reader, monkeypatch, first_parent, approved, previous_head
):
    """Clause 3's two position comparisons, one at a time.

    The previous-round head is not A here, so neither comparison stands in for
    the other; without clause 3 the check would refuse later, by clause 9's name.
    """
    monkeypatch.setattr(reader, "_clean_approval", lambda *args: True)
    head = "h" * 40
    claude_previous = carry_entry("claude-r1", "claude", "claude-empirical", previous_head, 1)
    sol_a = carry_entry("sol-r1", "gpt", "sol", approved, 1)
    claude_h = carry_entry("claude-r2", "claude", "claude-empirical", head, 2)
    with pytest.raises(reader.CarryWithheld) as raised:
        reader.carry_delta_receipt_check(
            claude_h, sol_a, (["src/app.py"], digest(["src/app.py"])),
            [claude_previous, sol_a, claude_h], first_parent, head, ["src/app.py"],
        )
    assert raised.value.clause == "3", str(raised.value)
    assert str(raised.value) == (
        f"clause 3: A {approved} and the previous-round head {previous_head} are not both older "
        f"than H {head} on its first-parent chain"
    )


@pytest.mark.parametrize(
    ("first_parent", "previous_head", "expected"),
    [
        pytest.param(["h" * 40, "p" * 40, "a" * 40], "p" * 40, ["h" * 40], id="control-previous-head-older"),
        pytest.param(["h" * 40, "a" * 40], "h" * 40, [], id="previous-head-is-H"),
        pytest.param(["n" * 40, "h" * 40, "a" * 40], "n" * 40, [], id="previous-head-newer-than-H"),
    ],
)
def test_carry_forward_candidates_needs_the_previous_round_head_older_than_h(
    reader, monkeypatch, first_parent, previous_head, expected
):
    """A re-review at H is a carry candidate only when its previous round reviewed an older chain commit."""
    head = "h" * 40
    receipts = [
        carry_entry("claude-r2", "claude", "claude-empirical", head, 2),
        carry_entry("claude-r1", "claude", "claude-empirical", previous_head, 1),
        carry_entry("sol-r1", "gpt", "sol", "a" * 40, 1),
    ]
    monkeypatch.setattr(reader, "_clean_approval", lambda *args: True)
    monkeypatch.setattr(reader, "_scope_at", lambda *args: ([], digest([])))

    carried = list(reader.carry_forward_candidates(
        receipts, first_parent, [], digest([]), git_dir="unused", base_ref="unused"
    ))

    assert [(rereviewed, current["path"], qualifying["path"]) for rereviewed, current, qualifying, _ in carried] == [
        (rereviewed, "claude-r2", "sol-r1") for rereviewed in expected
    ]


def test_delta_carry_clause_4_needs_a_clean_carried_approval(rig):
    """A Sol change request at A carries nothing, even beside a waiver line."""
    repo, approved, fixed, _, head = delta_carry_history(rig, [DOCS_FIX])
    delta_receipts(rig, repo, approved, head, sol={"verdict": "changes_requested", "bugs": 1})

    result = run_carry_forward(rig, repo, head, body=WAIVER_BODY)

    verb_refused(result.gate, "receipt_one_family_only")
    assert "carry_delta=" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("lane", "round_number"),
    [pytest.param("sol", 2, id="sol-r2"), pytest.param("codex", 1, id="codex-r1-same-round")],
)
def test_delta_carry_clause_5_refuses_a_later_gpt_change_request_on_the_chain(rig, lane, round_number):
    """A later GPT change request on a newer chain head is never skipped over, even with a waiver."""
    repo, approved, fixed, _, head = delta_carry_history(rig, [DOCS_FIX, {DELTA_DOC: "guide, twice\n"}])
    delta_receipts(rig, repo, approved, head)
    ci9_receipt(
        rig, lane, SOL if lane == "sol" else CODEX, fixed[0], round_number,
        files=pr_paths(repo, fixed[0]), verdict="changes_requested", bugs=1,
        name=f"pr-7-{lane}-r{round_number}/review-run.json",
    )

    result = run_carry_forward(rig, repo, head, body=WAIVER_BODY)

    assert_delta_withheld(result, rig, 5)


def test_delta_carry_clause_5_refuses_an_off_chain_gpt_receipt_of_a_higher_round(rig):
    repo, approved, fixed, off_chain, head = delta_carry_history(
        rig, [DOCS_FIX], side={DELTA_DOC: "guide, elsewhere\n"}
    )
    delta_receipts(rig, repo, approved, head)
    ci9_receipt(
        rig, "sol", SOL, off_chain, 2, files=pr_paths(repo, off_chain),
        verdict="changes_requested", bugs=1, name="pr-7-sol-r2/review-run.json",
    )

    result = run_carry_forward(rig, repo, head, body=WAIVER_BODY)

    assert_delta_withheld(result, rig, 5)
    assert "later than the carried round 1" in result.stdout


@pytest.mark.parametrize("which", ["carried", "other"])
def test_delta_carry_clause_5_needs_a_round_on_every_gpt_receipt(rig, which):
    repo, approved, fixed, _, head = delta_carry_history(rig, [DOCS_FIX, {DELTA_DOC: "guide, twice\n"}])
    if which == "carried":
        delta_receipts(rig, repo, approved, head, sol={"round_value": DROP})
    else:
        delta_receipts(rig, repo, approved, head)
        ci9_receipt(
            rig, "codex", CODEX, fixed[0], 1, files=pr_paths(repo, fixed[0]), round_value=DROP,
            name="pr-7-codex-r1/review-run.json",
        )

    result = run_carry_forward(rig, repo, head)

    assert_delta_withheld(result, rig, 5)
    assert "has no round" in result.stdout


def test_delta_carry_clause_7_keeps_lbr1_for_a_base_merge_that_touches_a_reviewed_path(rig):
    """A fix touched a reviewed doc; an older base merge in A..H touched a reviewed file too."""
    repo, target, _ = new_unrelated_repo(rig, "line1\nline2\nline3\n", path="src/app.py")
    repo_git(repo, "switch", "-c", "pr")
    target.write_text("line1-reviewed\nline2\nline3\n")
    delta_write(repo, DELTA_REVIEWED)
    approved = commit_all(repo, "reviewed pull request")
    repo_git(repo, "push", "-u", "origin", "pr")
    repo_git(repo, "switch", "main")
    target.write_text("line1\nline2\nline3-main\n")
    commit_all(repo, "advance main on a reviewed file")
    repo_git(repo, "push", "origin", "main")
    repo_git(repo, "switch", "pr")
    repo_git(repo, "merge", "--no-edit", "main")
    delta_write(repo, DOCS_FIX)
    head = commit_all(repo, "fix")
    repo_git(repo, "push", "origin", "pr")
    delta_receipts(rig, repo, approved, head)

    result = run_carry_forward(rig, repo, head)

    assert_delta_withheld(result, rig, 7)
    assert "touches src/app.py" in result.stdout


def test_delta_carry_clause_6_refuses_a_guard_tier_pull_request(rig):
    reviewed = dict(DELTA_REVIEWED, **{"scripts/merge-pr.sh": "#!/bin/sh\n"})
    repo, approved, fixed, _, head = delta_carry_history(rig, [DOCS_FIX], reviewed=reviewed)
    delta_receipts(rig, repo, approved, head, tier="guard", claude_model=OPUS)

    result = run_carry_forward(rig, repo, head)

    assert_delta_withheld(result, rig, 6)


def test_delta_carry_clause_7_refuses_a_docs_delta_with_one_code_file(rig):
    repo, approved, fixed, _, head = delta_carry_history(
        rig, [dict(DOCS_FIX, **{"src/extra.py": "EXTRA = 1\n"})]
    )
    delta_receipts(rig, repo, approved, head)

    result = run_carry_forward(rig, repo, head)

    assert_delta_withheld(result, rig, 7)


@pytest.mark.parametrize(
    ("reviewed_path", "base_files", "touched"),
    [
        pytest.param("tests/conftest.py", None, "tests/conftest.py", id="conftest"),
        pytest.param("tests/helper_rig.py", None, "tests/helper_rig.py", id="helper"),
        pytest.param("src/test_util.py", None, "src/test_util.py", id="non-tests-dir"),
        pytest.param(
            DELTA_TEST, {"src/runner.py": "from tests import test_app\n"}, DELTA_TEST, id="python-import",
        ),
        pytest.param(
            DELTA_TEST, {"scripts/run-tests.sh": "python3 -m pytest tests/test_app.py\n"}, DELTA_TEST,
            id="shell-caller",
        ),
        pytest.param(
            DELTA_TEST,
            {".github/workflows/tests.yml": (
                "name: Tests\non: [push]\njobs:\n  t:\n    runs-on: ubuntu-latest\n"
                "    steps: [{run: 'python3 -m pytest tests/test_app.py'}]\n"
            )},
            DELTA_TEST, id="workflow-caller",
        ),
    ],
)
def test_delta_carry_clause_7_refuses_a_path_that_is_not_test_only(rig, reviewed_path, base_files, touched):
    reviewed = {DELTA_DOC: "guide\n", reviewed_path: "VALUE = 1\n"}
    repo, approved, fixed, _, head = delta_carry_history(
        rig, [{reviewed_path: "VALUE = 2\n"}], reviewed=reviewed, base_files=base_files,
    )
    delta_receipts(rig, repo, approved, head)

    result = run_carry_forward(rig, repo, head)

    assert_delta_withheld(result, rig, 7, path=touched)


@pytest.mark.parametrize(
    ("base_files", "caller"),
    [
        pytest.param(
            {
                "src/runner.py": "from tests import VALUE\n",
                "tests/__init__.py": "from tests.test_app import VALUE\n",
            },
            "tests/__init__.py", id="re-export-through-tests-init",
        ),
        pytest.param(
            {
                "src/runner.py": "from tests.support import VALUE\n",
                "tests/support.py": "from tests.test_app import VALUE\n",
            },
            "tests/support.py", id="helper-chain-through-tests-support",
        ),
    ],
)
def test_delta_carry_clause_7_refuses_a_test_module_a_tests_file_names(rig, base_files, caller):
    """The caller check closes the import chain: a file under tests that names the stem refuses.

    src/runner.py never names test_app; it reaches the module through a file
    in the tests package that does, so the fix changes code production runs.
    """
    reviewed = {DELTA_DOC: "guide\n", DELTA_TEST: "VALUE = 1\n"}
    repo, approved, fixed, _, head = delta_carry_history(
        rig, [{DELTA_TEST: "VALUE = 2\n"}], reviewed=reviewed, base_files=base_files,
    )
    delta_receipts(rig, repo, approved, head)

    result = run_carry_forward(rig, repo, head)

    assert_delta_withheld(result, rig, 7, path=DELTA_TEST)
    assert f"test module {DELTA_TEST} is named by {caller})" in result.stdout, result.stdout


def test_delta_carry_clause_7_refuses_a_mixed_docs_and_test_delta(rig):
    repo, approved, fixed, _, head = delta_carry_history(rig, [dict(DOCS_FIX, **TESTS_FIX)])
    delta_receipts(rig, repo, approved, head)

    result = run_carry_forward(rig, repo, head)

    assert_delta_withheld(result, rig, 7)


@pytest.mark.parametrize(
    ("path", "condition"),
    [
        ("tests/test_app.py", None),
        ("pkg/tests/test_x_2.py", None),
        ("tests/conftest.py", "is not a test module"),
        ("tests/receipt_rig.py", "is not a test module"),
        ("tests/test_app.sh", "is not a test module"),
        ("tests/test-app.py", "is not a test module"),
        ("tests/test_.py", "is not a test module"),
        ("src/test_app.py", "has no tests segment"),
        ("testsuite/test_app.py", "has no tests segment"),
        ("Tests/test_app.py", "has no tests segment"),
        ("scripts/ci/tests/test_gate.py", "is a guard path"),
        ("tests//test_app.py", "is not a repository path"),
        ("/tests/test_app.py", "is not a repository path"),
        ("tests/../tests/test_app.py", "is not a repository path"),
    ],
)
def test_test_only_path_conditions(reader, path, condition):
    problem = reader.test_only_path_problem(path)
    if condition is None:
        assert problem is None
    else:
        assert problem is not None and condition in problem, problem


@pytest.mark.parametrize(
    ("listing", "accepted"),
    [
        (b"100644 blob " + b"1" * 40 + b"\tdocs/a.md\0100755 blob " + b"2" * 40 + b"\trun.sh\0", True),
        (b"", True),
        (b"120000 blob " + b"1" * 40 + b"\tlink\0", False),
        (b"160000 commit " + b"1" * 40 + b"\tvendor/sub\0", False),
        (b"040000 tree " + b"1" * 40 + b"\tdir\0", False),
        (b"100664 blob " + b"1" * 40 + b"\tlegacy\0", False),
        (b"100644 commit " + b"1" * 40 + b"\tod\0", False),
        (b"100644 blob " + b"1" * 40 + b"\tunterminated", False),
        (b"100644 blob " + b"1" * 40 + b" docs/a.md\0", False),
    ],
    ids=["regular", "empty", "symlink", "submodule", "tree", "other-mode", "not-a-blob",
         "unterminated", "no-tab"],
)
def test_delta_carry_mode_parser_accepts_only_regular_files(reader, listing, accepted):
    assert (reader.carry_delta_mode_problem(listing) is None) == accepted


@pytest.mark.parametrize(
    ("base_files", "base_after", "reviewed_extra"),
    [
        pytest.param({"old-link": ("link", "base.txt")}, {"old-link": None}, None, id="link-in-H-only"),
        pytest.param(None, {"new-link": ("link", "base.txt")}, None, id="link-on-the-base-only"),
        pytest.param(
            {"docs/a.md": ("link", "b.md"), "docs/b.md": ("link", "target.md"), "docs/target.md": "t\n"},
            None, None, id="chained-links",
        ),
        pytest.param({"vendor/sub": ("gitlink", "e" * 40)}, None, None, id="submodule"),
        pytest.param(None, {"src/app.py": "line1-main\nline2\nline3\n"}, None, id="conflicted-merge-tree"),
    ],
)
def test_delta_carry_clause_8_refuses_any_link_or_a_conflicted_merge(rig, base_files, base_after, reviewed_extra):
    repo, approved, fixed, _, head = delta_carry_history(
        rig, [DOCS_FIX], base_files=base_files, base_after=base_after,
    )
    if base_files and "vendor/sub" in base_files:
        assert "160000 commit" in repo_git(repo, "ls-tree", "-r", head)
    delta_receipts(rig, repo, approved, head)

    result = run_carry_forward(rig, repo, head)

    assert_delta_withheld(result, rig, 8)


@pytest.mark.parametrize("fix", [DOCS_FIX, TESTS_FIX], ids=["docs", "tests"])
def test_delta_carry_clause_9_needs_claude_clean_at_A(rig, fix):
    repo, approved, fixed, _, head = delta_carry_history(rig, [fix])
    delta_receipts(rig, repo, approved, head, claude={"verdict": "changes_requested", "bugs": 1})

    result = run_carry_forward(rig, repo, head)

    path = DELTA_DOC if fix is DOCS_FIX else DELTA_TEST
    assert_delta_withheld(result, rig, 9, path=path)


def delta_reader(rig, repo, head, *extra, draft=False):
    """review_receipts.py unrelated at `head`, on a state read whose draft flag is `draft`."""
    rig.set_pr(head=head, base_oid=repo_git(repo, "rev-parse", "main"), draft=draft)
    files_lines(rig)
    env = receipt_rig.env(
        rig.dir,
        PATH=f"{rig.bindir}:{os.environ['PATH']}",
        MERGE_TEST_DIR=str(rig.dir),
        MERGE_TEST_REAL_GIT=shutil.which("git"),
        MERGE_TEST_REPOSITORY=str(rig.dir / "origin.git"),
        GH_NO_RUNS="1",
    )
    return subprocess.run(
        [sys.executable, "-I", str(rig.script.parent / "review_receipts.py"), "unrelated", head,
         str(rig.store), "7", "--files", str(rig.dir / "files.lines"), "--owner", "example",
         "--repo", "repo", *extra],
        input=(rig.dir / "state.json").read_bytes(), env=env, capture_output=True, cwd=repo,
    )


def copy_render_dependencies(rig):
    """Keep the reader's render-time imports and optics defaults in the rig."""
    for relative in (
        "scripts/roll_land_required.py",
        "scripts/check-pr-optics.py",
        "skills/_lib/harness_root.py",
        "skills/_lib/overrides.py",
        "skills/orchestrate/config.json",
    ):
        destination = rig.script.parent.parent / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, destination)


@pytest.mark.parametrize("draft", [False, True], ids=["ready", "draft"])
def test_delta_carry_without_ci_names_the_carry_on_a_draft_or_ready_pull_request(rig, draft):
    """roll-land's READY flip reads this line while the pull request is still a draft."""
    repo, approved, fixed, _, head = delta_carry_history(rig, [TESTS_FIX])
    delta_receipts(rig, repo, approved, head)

    render_dir = rig.dir / "render"
    render_dir.mkdir()
    copy_render_dependencies(rig)
    result = delta_reader(rig, repo, head, "--without-ci", "--render", str(render_dir), draft=draft)

    assert result.returncode == 0, result.stdout + result.stderr
    line = result.stdout.decode().strip()
    assert re.fullmatch(
        rf"ok unrelated approved={head} head={head} conditions=a,b,c,d base=main "
        rf"base_oid=[0-9a-f]{{40}} files_sha256=[0-9a-f]{{64}} carry_delta=tests carried={approved}",
        line,
    ), line
    block = (render_dir / "review.md").read_text()
    assert "Round 2; lane claude-empirical; family claude" in block
    assert "Round 1; lane sol; family gpt" in block
    assert f"head {head[:8]}" in block
    assert f"head {approved[:8]}" in block
    assert "Round 1; lane claude-empirical" not in block, "uncertified earlier Claude receipt rendered"


def test_delta_carry_merge_proof_still_refuses_a_draft(rig):
    """Only --without-ci reads a draft: the checked `unrelated` verb still refuses it."""
    repo, approved, fixed, _, head = delta_carry_history(rig, [DOCS_FIX])
    delta_receipts(rig, repo, approved, head)

    result = delta_reader(rig, repo, head, draft=True)

    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout.decode().strip() == "pr_is_draft"


# The Sol refusal pair (owner election of 2026-11-20, for pull requests whose
# Sol review the provider refuses under its policy): one Claude-family receipt
# and the store's record of two cyber_policy refusals on the head, the
# original brief's run then the rephrased brief's, merge on the direct path as
# `sol_refused`, and only with the line the tool derives from that record in
# the body. The record's grammar and the line are restated here, so the tests
# do not read the reader's tables.
SOL_REFUSED_REASON = (
    "review_run_sol_refused_twice: code=cyber_policy (the original brief and the rephrased "
    "brief; events /s/pr-7-sol-r1.result.events.jsonl and /s/pr-7-sol-r1.rephrase.result.events.jsonl)"
)
FIRST_EVENTS = "2" * 64
SECOND_EVENTS = "4" * 64


def refusal_record(code="cyber_policy") -> dict:
    return {
        "schema": "sol-refusal/v1",
        "code": code,
        "attempts": [
            {
                "brief": "original", "brief_path": "/s/pr-7-sol-r1.brief.md", "brief_sha256": "1" * 64,
                "events_path": "/s/pr-7-sol-r1.result.events.jsonl", "events_sha256": FIRST_EVENTS,
            },
            {
                "brief": "rephrased", "brief_path": "/s/pr-7-sol-r1.rephrase.brief.md",
                "brief_sha256": "3" * 64,
                "events_path": "/s/pr-7-sol-r1.rephrase.result.events.jsonl", "events_sha256": SECOND_EVENTS,
            },
        ],
    }


DEFAULT_REFUSAL = object()


def refused_receipt(head=SHA, reason=SOL_REFUSED_REASON, refusal=DEFAULT_REFUSAL, **fields) -> dict:
    """The crashed receipt `scripts/review run` writes for a Sol round refused twice."""
    doc = receipt("sol", None, head=head, bugs=None, verdict="crashed")
    doc.update({
        "result_path": None,
        "failure": {"reason": reason, "exit_code": 1, "log_path": "/s/log", "raw_output_path": "/s/events"},
    })
    if refusal is DEFAULT_REFUSAL:
        doc["refusal"] = refusal_record()
    elif refusal is not DROP:
        doc["refusal"] = refusal
    doc.update(fields)
    return doc


def refused_line(head=SHA, code="cyber_policy", first=FIRST_EVENTS, second=SECOND_EVENTS) -> str:
    return (
        f"Sol review refused twice: the provider refused the Sol review of head {head} with code "
        f"{code} on the original brief (events sha256 {first}) and again on the rephrased brief "
        f"(events sha256 {second}), so under the owner election of 2026-11-20 the fresh-context "
        "Claude review is the whole gate for this pull request."
    )


def sol_refused_pair(rig, *, claude=None, refusal=None, body=None, name="pr-7-sol-r1/review-run.json"):
    """A clean Claude receipt and the Sol refusal pair on SHA, with the derived line in the body."""
    rig.write("pr-7-claude-empirical-r1/review-run.json", claude or tiered("claude-empirical", SONNET, "docs"))
    if refusal is not DROP:
        rig.write(name, refusal or refused_receipt())
    rig.set_pr(body=f"Summary\n\n{refused_line()}\n" if body is None else body)


def assert_record_refused(result, rig, why=None, lane="sol", verdict="crashed"):
    """The refusal record refuses as any failed receipt: by its grammar (why None), or,
    well-formed, because the rest of the head does not let it count."""
    path = os.path.realpath(rig.store / "pr-7-sol-r1" / "review-run.json")
    hint = (
        "adjudicate it with `scripts/review adjudicate`, or re-run the lane"
        if verdict == "unparseable"
        else "re-run the lane at the same --round"
    )
    reason = f"receipt_not_approved: {path} lane={lane} verdict={verdict} ({hint})"
    if why is not None:
        reason += f" sol_refused_not_counted={why}"
    assert (result.returncode, result.stdout) == (2, reason + "\n"), (result.stdout, result.stderr)


def test_g1_claude_and_the_sol_refusal_pair_merge_as_sol_refused(rig):
    """G1: a clean Claude receipt, a counting refusal record and the derived line pass the
    gate, marked sol_refused."""
    sol_refused_pair(rig)
    result = merge_verb(rig)
    verb_ok(result)
    assert result.stdout.endswith(" sol_refused\n"), result.stdout


def test_g1_the_merge_and_recheck_readers_print_the_kind(rig):
    """G1: `merge` ends its line ` sol_refused` and `recheck` prints `ok sol_refused`,
    never the family."""
    sol_refused_pair(rig)
    merge = gate_reader(rig, "merge")
    assert merge.returncode == 0, merge.stdout
    assert merge.stdout.decode().rstrip("\n").endswith(f"files_sha256={digest(['notes.md'])} sol_refused")
    recheck = gate_reader(rig, "recheck")
    assert (recheck.returncode, recheck.stdout.decode()) == (0, "ok sol_refused\n")


def test_n1_a_refusal_record_with_one_attempt_never_counts(rig):
    record = refusal_record()
    record["attempts"] = record["attempts"][:1]
    sol_refused_pair(rig, refusal=refused_receipt(refusal=record))
    assert_record_refused(merge_verb(rig), rig)


@pytest.mark.parametrize(
    "attempts",
    [
        pytest.param(lambda a: [a[0], a[0]], id="two-originals"),
        pytest.param(lambda a: [a[1], a[0]], id="rephrased-first"),
        pytest.param(lambda a: [a[0], {**a[1], "events_sha256": a[0]["events_sha256"]}], id="same-events"),
        pytest.param(lambda a: [a[0], {**a[1], "brief_sha256": a[0]["brief_sha256"]}], id="same-brief"),
        pytest.param(lambda a: [a[0], {**a[1], "events_sha256": "4" * 63}], id="short-digest"),
        pytest.param(lambda a: [a[0], {**a[1], "events_sha256": "A" * 64}], id="upper-digest"),
        pytest.param(lambda a: [a[0], {**a[1], "extra": 1}], id="extra-key"),
        pytest.param(lambda a: [a[0], {k: v for k, v in a[1].items() if k != "brief_path"}], id="no-path"),
        pytest.param(lambda a: [a[0], {**a[1], "events_path": ""}], id="empty-path"),
        pytest.param(lambda a: [*a, a[1]], id="three-attempts"),
    ],
)
def test_n1_a_refusal_record_outside_its_grammar_never_counts(rig, attempts):
    """I2: each near miss of the attempts grammar refuses as a failed receipt."""
    record = refusal_record()
    record["attempts"] = attempts(record["attempts"])
    sol_refused_pair(rig, refusal=refused_receipt(refusal=record))
    assert_record_refused(merge_verb(rig), rig)


def test_n2_a_refusal_record_on_another_head_never_counts(rig):
    """N2: the store's refusal record names another head; the line names this one."""
    sol_refused_pair(rig, refusal=refused_receipt(head=OTHER))
    result = merge_verb(rig)
    verb_refused(result, "receipt_one_family_only: have claude, need claude and gpt on")


@pytest.mark.parametrize(
    ("doc", "lane", "verdict"),
    [
        pytest.param(lambda: refused_receipt(refusal=DROP), "sol", "crashed", id="reason-without-record"),
        pytest.param(
            lambda: refused_receipt(reason="review_run_lane_failed: exit=1"), "sol", "crashed",
            id="record-under-a-plain-crash",
        ),
        pytest.param(
            lambda: refused_receipt(reason="review_run_sol_refused_twice: code=cyber_policy_review"),
            "sol", "crashed", id="reason-longer-code",
        ),
        pytest.param(
            lambda: refused_receipt(refusal={**refusal_record(), "note": "x"}), "sol", "crashed",
            id="record-extra-key",
        ),
        pytest.param(
            lambda: refused_receipt(refusal={**refusal_record(), "schema": "sol-refusal/v2"}), "sol", "crashed",
            id="schema",
        ),
        pytest.param(lambda: refused_receipt(verdict="unparseable"), "sol", "unparseable", id="unparseable"),
        pytest.param(lambda: refused_receipt(lane="codex"), "codex", "crashed", id="lane-codex"),
    ],
)
def test_n3_a_crash_mislabelled_as_a_refusal_never_counts(rig, doc, lane, verdict):
    """N3: the reason text without the record, the record under a plain crash's reason,
    and each other near miss of the receipt's own fields refuse as a failed receipt."""
    sol_refused_pair(rig, refusal=doc())
    assert_record_refused(merge_verb(rig), rig, lane=lane, verdict=verdict)


@pytest.mark.parametrize(
    "name",
    [
        "pr-7-sol-r1-adjudicated/review-run.json",
        "pr-7-codex-r1/review-run.json",
        "pr-8-sol-r1/review-run.json",
        "sol/review-run.json",
    ],
)
def test_n3_a_refusal_record_outside_the_runners_directory_never_counts(rig, name):
    sol_refused_pair(rig, name=name)
    result = rig.run()
    assert result.returncode == 2, result.stderr
    assert "merge-pr: refused: " in result.stderr, result.stderr
    assert rig.merges() == []
    assert not (rig.dir / "sol-refused-merges.log").exists()


def test_n4_a_refusal_with_another_code_never_counts(rig):
    """N4: a record of two rate_limit refusals, with the line derived for it, refuses."""
    sol_refused_pair(
        rig,
        refusal=refused_receipt(
            reason="review_run_sol_refused_twice: code=rate_limit", refusal=refusal_record("rate_limit")
        ),
        body=f"Summary\n\n{refused_line(code='rate_limit')}\n",
    )
    assert_record_refused(merge_verb(rig), rig)


def test_n5_the_line_without_a_refusal_record_never_merges(rig):
    """N5: the line alone, with no record in the store, is the ordinary one-family refusal."""
    sol_refused_pair(rig, refusal=DROP)
    result = merge_verb(rig)
    verb_refused(result, f"receipt_one_family_only: have claude, need claude and gpt on {SHA}")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(lambda line: f"Summary\n\n{line[:-1]}!\n", id="one-character"),
        pytest.param(lambda line: f"Summary\n\n {line}\n", id="leading-space"),
        pytest.param(lambda line: f"Summary\n\n{line} \n", id="trailing-space"),
        pytest.param(lambda line: f"Summary\n\n- {line}\n", id="bullet"),
        pytest.param(lambda line: f"Summary\n\n    {line}\n", id="indented"),
        pytest.param(lambda line: f"Summary\n\n```\n{line}\n```\n", id="fenced"),
        pytest.param(lambda line: f"Summary\n<!-- x -->\n{line}\n", id="below-raw-html"),
        pytest.param(lambda line: f"Summary\n\n{line.replace(SHA, OTHER)}\n", id="other-head"),
        pytest.param(lambda line: f"Summary\n\n{line.replace(FIRST_EVENTS, '5' * 64)}\n", id="other-events"),
        pytest.param(lambda line: f"Summary\n\n{line.lower()}\n", id="lower-case"),
        pytest.param(lambda line: "Summary\n", id="absent"),
    ],
)
def test_n6_a_line_that_is_not_the_derived_line_byte_for_byte_refuses(rig, body):
    """N6 and I2: only the derived line itself, visible, counts; each near miss refuses."""
    sol_refused_pair(rig, body=body(refused_line()))
    result = merge_verb(rig)
    verb_refused(result, "receipt_sol_refused_line_missing: no visible line of the body is the line "
        f"`review_receipts.py sol-refused-line` derives for {SHA}")


def test_n7_a_claude_open_bug_refuses_even_with_a_waiver(rig):
    """N7: no waiver line is read on the Sol refusal pair."""
    sol_refused_pair(
        rig,
        claude=tiered("claude-empirical", SONNET, "docs", open_bugs=1, verdict="changes_requested"),
        body=f"{WAIVER_BODY}\n{refused_line()}\n",
    )
    assert_record_refused(merge_verb(rig), rig, "claude_open_bug")


def test_n7_an_untiered_claude_receipt_never_counts_the_pair(rig):
    sol_refused_pair(rig, claude=tiered("claude-empirical", SONNET, "docs", tier=DROP))
    result = rig.run()
    assert result.returncode == 2, result.stderr
    assert rig.merges() == []


def test_n9_a_gpt_receipt_on_the_head_too_refuses_the_record(rig):
    """N9: a GPT-family receipt on the head means the record does not count; the failed
    receipt refuses as it always has."""
    sol_refused_pair(rig)
    rig.write("pr-7-codex-r1/review-run.json", tiered("codex", CODEX, "docs"))
    assert_record_refused(merge_verb(rig), rig, "gpt_receipt_on_head")


def test_n9_no_claude_receipt_refuses_the_record(rig):
    rig.write("pr-7-sol-r1/review-run.json", refused_receipt())
    rig.set_pr(body=f"Summary\n\n{refused_line()}\n")
    assert_record_refused(merge_verb(rig), rig, "no_claude_receipt")


def test_a_gpt_receipt_filed_between_the_reads_refuses_the_pair(rig):
    """I3: a GPT-family receipt that lands in the store between read 1 and the recheck
    stops the record counting at the recheck."""
    sol_refused_pair(rig)
    files_sha256 = files_sha256_of(merge_verb(rig))
    rig.write("pr-7-codex-r1/review-run.json", tiered("codex", CODEX, "docs"))
    assert_record_refused(recheck_verb(rig, files_sha256), rig, "gpt_receipt_on_head")


# The reader's two other entry points for the pair: `ready`, which roll-land.sh
# runs before its flip, and `sol-refused-line`, which prints the body line.
def ready_cli(rig, head=SHA):
    return reader_cli(rig, "ready", head, str(rig.store), "7", "--repo", URL_REPO)


def line_cli(rig, head=SHA, repo=URL_REPO, number="7"):
    return reader_cli(rig, "sol-refused-line", head, str(rig.store), number, "--repo", repo)


def test_ready_reports_the_sol_refusal_pair(rig):
    sol_refused_pair(rig)
    render_dir = rig.dir / "render"
    render_dir.mkdir()
    copy_render_dependencies(rig)
    result = reader_cli(rig, "ready", SHA, str(rig.store), "7", "--repo", URL_REPO,
                        "--render", str(render_dir))
    assert (result.returncode, result.stdout.decode()) == (0, f"ok ready head={SHA} families=claude sol_refused\n")
    block = (render_dir / "review.md").read_text()
    assert "lane claude-empirical; family claude" in block
    assert "lane sol;" not in block
    assert "- " + refused_line() not in block.splitlines(), "certified Sol refusal repeated in review"
    line = line_cli(rig)
    assert (line.returncode, line.stdout.decode()) == (0, refused_line() + "\n")


def test_ready_keeps_its_plain_line_on_a_two_family_pair(rig):
    rig.write("pr-7-claude-empirical-r1/review-run.json", tiered("claude-empirical", SONNET, "docs"))
    rig.write("pr-7-sol-r1/review-run.json", tiered("sol", SOL, "docs"))
    result = ready_cli(rig)
    assert (result.returncode, result.stdout.decode()) == (0, f"ok ready head={SHA} families=claude,gpt\n")


def test_ready_refuses_a_claude_open_bug_on_the_pair(rig):
    sol_refused_pair(rig, claude=tiered("claude-empirical", SONNET, "docs", open_bugs=1, verdict="changes_requested"))
    result = ready_cli(rig)
    assert result.returncode == 2
    assert result.stdout.decode().startswith("receipt_not_approved: ")
    assert result.stdout.decode().rstrip("\n").endswith(" sol_refused_not_counted=claude_open_bug")


def test_sol_refused_line_prints_the_derived_line(rig):
    sol_refused_pair(rig)
    result = line_cli(rig)
    assert (result.returncode, result.stdout.decode()) == (0, refused_line() + "\n")


def test_sol_refused_line_reads_the_latest_rounds_record(rig):
    sol_refused_pair(rig)
    later = refusal_record()
    later["attempts"][0]["events_sha256"] = "6" * 64
    later["attempts"][1]["events_sha256"] = "7" * 64
    rig.write("pr-7-sol-r2/review-run.json", refused_receipt(refusal=later, round=2))
    result = line_cli(rig)
    assert (result.returncode, result.stdout.decode()) == (
        0, refused_line(first="6" * 64, second="7" * 64) + "\n",
    )


def test_sol_refused_line_is_unavailable_without_a_counted_record(rig):
    rig.write("pr-7-claude-empirical-r1/review-run.json", tiered("claude-empirical", SONNET, "docs"))
    rig.write("pr-7-sol-r1/review-run.json", tiered("sol", SOL, "docs"))
    result = line_cli(rig)
    assert (result.returncode, result.stdout.decode()) == (
        2, f"sol_refused_line_unavailable: no counted pair of Sol refusals names {SHA}\n",
    )


def test_sol_refused_line_refuses_a_record_on_another_head(rig):
    """N2, through the line tool: a record on another head gives no line for this one."""
    sol_refused_pair(rig, refusal=refused_receipt(head=OTHER))
    result = line_cli(rig)
    assert result.returncode == 2
    assert result.stdout.decode().startswith(f"receipt_one_family_only: have claude, need claude and gpt on {SHA}")


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        pytest.param({"head": "abc"}, "sol_refused_line_argument_invalid: <sha> 'abc'", id="sha"),
        pytest.param({"repo": "example"}, "sol_refused_line_argument_invalid: --repo 'example'", id="repo"),
        pytest.param({"number": "07"}, "sol_refused_line_argument_invalid: <pr number> '07'", id="number"),
    ],
)
def test_sol_refused_line_refuses_malformed_arguments(rig, args, reason):
    sol_refused_pair(rig)
    result = line_cli(rig, **args)
    assert (result.returncode, result.stdout.decode()) == (2, reason + "\n")


# CI-ONE-RUN-PER-HEAD1: one green full-tier run on the exact head certifies
# it, whenever it was created (owner decision 2026-11-23). Condition (e)
# (post_ready_runs_green) and the direct path's verdict
# (merge_pr_runs.bound_runs_verdict) read every run on the head and class
# each one: certifying, neutral (a cheap-tier run, a required job skipped),
# in flight or red. Neither reads READY or a draft event; the train's L5 and
# L6 keep the created-after-READY window (ready_window). Each case below runs
# through condition (e) itself and through the verdict.

ONE_RUN_EXPECTED = {SKILLS_YML: "Skills CI"}
# A cheap-tier Skills CI run, as GitHub concludes it: the admitting step and
# the long job skipped.
CHEAP = [skills_job(LINTS, admission="skipped"), skills_job(SUITE_3, "skipped")]
# A full-tier run with one skipped job outside the required set.
FULL_PLUS_SKIPPED = [*FULL, skills_job("skills docs", "skipped")]
# An hour before the rig's READY event (10:00): READY plays no part.
BEFORE_READY_RUN = "2026-10-25T09:00:00Z"
E_REFUSED = "unrelated_update_refused: e "


def sk(run_id, created, **change):
    """A Skills CI pull_request run of this pull request's branch on SHA, named as GitHub names it."""
    return run(run_id, path=SKILLS_YML, created=created, name="Skills CI", **change)


def one_run_reads(monkeypatch, reader, runs, jobs, pulls=(SELF_PULL,)):
    """The reads condition (e) and the verdict make, served here. READY, the
    timeline and the pull request record are never read: any other read fails."""
    reads = []

    def pages(condition, endpoint):
        reads.append(endpoint)
        if "/actions/runs?" in endpoint:
            return [{"workflow_runs": [dict(item) for item in runs]}]
        found = re.search(r"/actions/runs/([0-9]+)/jobs\?", endpoint)
        if found:
            return [jobs_page(jobs[int(found.group(1))])]
        if "/pulls?" in endpoint:
            return [list(pulls)]
        raise AssertionError("an unexpected read: %s" % endpoint)

    def no_ready(slug, number):
        raise AssertionError("READY was read")

    monkeypatch.setattr(reader, "_json_pages", pages)
    monkeypatch.setattr(reader, "_ready_time", no_ready)
    return reads


def condition_e(monkeypatch, reader, runs, jobs, required=None, expected=None, pulls=(SELF_PULL,)):
    """Condition (e) on SHA, bound to roll/fixture: {path: certifying ids}, or its refusal's text."""
    reads = one_run_reads(monkeypatch, reader, runs, jobs, pulls)
    try:
        certified = reader.post_ready_runs_green(
            URL_REPO, 7, SHA, SKILLS_REQUIRED if required is None else required,
            ONE_RUN_EXPECTED if expected is None else expected, head_branch="roll/fixture",
        )
    except reader.Refusal as refusal:
        return str(refusal), reads
    return {path: [item["id"] for item in listed] for path, listed in certified.items()}, reads


def one_run_verdict(monkeypatch, runs, jobs, required=None, expected=None, pulls=(SELF_PULL,)):
    """merge_pr_runs.bound_runs_verdict on SHA, on a fresh reader of its own."""
    direct = direct_checker(monkeypatch)
    fresh = direct.load_reader()
    reads = one_run_reads(monkeypatch, fresh, runs, jobs, pulls)
    verdict = direct.bound_runs_verdict(
        fresh, URL_REPO, 7, SHA, "roll/fixture", URL_REPO,
        SKILLS_REQUIRED if required is None else required, ONE_RUN_EXPECTED if expected is None else expected,
    )
    return verdict, reads


def test_one_run_a1_a_full_green_created_before_ready_certifies(monkeypatch, reader):
    """A1: the only run is full-tier and green, an hour before READY; nothing later."""
    runs, jobs = [sk(101, BEFORE_READY_RUN)], {101: FULL}
    outcome, reads = condition_e(monkeypatch, reader, runs, jobs)
    assert outcome == {SKILLS_YML: [101]}
    assert not [endpoint for endpoint in reads if "/timeline" in endpoint or "/pulls/" in endpoint]
    verdict, reads = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == ("green", "", [(SKILLS_YML, 101, "Skills CI")]), verdict
    assert not [endpoint for endpoint in reads if "/timeline" in endpoint or "/pulls/" in endpoint]


def test_one_run_a2_a_cheap_run_then_a_full_green_with_a_skipped_extra_job_certifies(monkeypatch, reader, capsys):
    """A2, the normal flow: a cheap run, then a full green that skipped one job outside the required set.

    The full run skipped a job, so it supersedes nothing; the cheap run is neutral on its own.
    """
    runs = [sk(102, "2026-10-25T10:02:00Z"), sk(101, "2026-10-25T10:01:00Z")]
    jobs = {101: CHEAP, 102: FULL_PLUS_SKIPPED}
    assert condition_e(monkeypatch, reader, runs, jobs)[0] == {SKILLS_YML: [102]}
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == ("green", "", [(SKILLS_YML, 102, "Skills CI")]), verdict
    assert "superseded:" not in capsys.readouterr().err


def test_one_run_a3_a_later_cheap_run_neither_certifies_nor_refuses(monkeypatch, reader, capsys):
    """A3: a full green, then a later cheap run on the same head; the verdict names the full run."""
    runs = [sk(102, "2026-10-25T10:02:00Z"), sk(101, "2026-10-25T10:01:00Z")]
    jobs = {101: FULL, 102: CHEAP}
    assert condition_e(monkeypatch, reader, runs, jobs)[0] == {SKILLS_YML: [101]}
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == ("green", "", [(SKILLS_YML, 101, "Skills CI")]), verdict
    assert "superseded:" not in capsys.readouterr().err


def test_one_run_m1_a_required_job_skipped_in_the_only_candidate_refuses(monkeypatch, reader):
    """M1: every other job and the admitting step succeeded; the long job was skipped."""
    runs, jobs = [sk(101, BEFORE_READY_RUN)], {101: PATH_FILTERED}
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs)
    assert outcome == E_REFUSED + f"workflow run 101 job {SUITE_3} conclusion='skipped'"
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == ("refused", f"run 101 (Skills CI) job {SUITE_3} conclusion=skipped", []), verdict


def test_one_run_m2_the_only_full_green_on_another_head_refuses(monkeypatch, reader):
    """M2: the head compare. Condition (e) refuses the run by its head; the verdict's binding drops it."""
    runs, jobs = [sk(101, BEFORE_READY_RUN, head_sha=OTHER)], {101: FULL}
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs)
    assert outcome == E_REFUSED + f"workflow run 101 names head {OTHER!r}"
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    # No bound run yet: never green, and the reason names the run the binding dropped.
    assert verdict == ("not_yet", f"run 101 (Skills CI) head_sha {OTHER} is not {SHA}", []), verdict


def test_one_run_m2_the_only_full_green_of_another_branch_refuses_the_direct_path(monkeypatch):
    """M2: same head, another head branch. The binding is the direct path's (merge_pr_runs.binding_problem)."""
    runs, jobs = [sk(101, BEFORE_READY_RUN, head_branch="roll/other")], {101: FULL}
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == (
        "not_yet", f"run 101 (Skills CI) head roll/other@{URL_REPO} is not this pull request's", [],
    ), verdict


def test_one_run_m4_an_unresolved_required_set_needs_every_job_to_succeed(monkeypatch, reader):
    """M4: the set is None (unresolved, empty or unreadable), so the skipped extra job is a required one."""
    runs, jobs = [sk(101, BEFORE_READY_RUN)], {101: FULL_PLUS_SKIPPED}
    required = {SKILLS_YML: None}
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs, required=required)
    assert outcome == E_REFUSED + "workflow run 101 job skills docs conclusion='skipped'"
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs, required=required)
    assert verdict == ("refused", "run 101 (Skills CI) job skills docs conclusion=skipped", []), verdict


@pytest.mark.parametrize("cheap_ids", [(101,), (102, 101)], ids=["one-cheap-run", "two-cheap-runs"])
def test_one_run_m5_cheap_runs_alone_never_certify(monkeypatch, reader, cheap_ids):
    """M5: only neutral runs; refused, not not_yet, since waiting starts no full run."""
    runs = [sk(run_id, "2026-10-25T10:%02d:00Z" % (run_id - 100)) for run_id in cheap_ids]
    jobs = {run_id: CHEAP for run_id in cheap_ids}
    first = cheap_ids[0]
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs)
    assert outcome == E_REFUSED + f"workflow run {first} job {SUITE_3} conclusion='skipped'"
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == ("refused", f"run {first} (Skills CI) job {SUITE_3} conclusion=skipped", []), verdict


def test_one_run_m5_a_workflow_with_only_a_cheap_run_refuses_beside_another_workflows_full_green(monkeypatch, reader):
    """M5: every workflow with a run needs a certifying one, expected or not."""
    runs = [sk(101, BEFORE_READY_RUN), run(201, path=CI_YML, name="CI", created=BEFORE_READY_RUN)]
    jobs = {101: FULL, 201: CI_PATH_FILTERED}
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs)
    assert outcome == E_REFUSED + "workflow run 201 job other conclusion='skipped'"
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == ("refused", "run 201 (CI) job other conclusion=skipped", []), verdict


@pytest.mark.parametrize("order", ["bad-first", "green-first"])
@pytest.mark.parametrize("bad,shown", [
    ({"conclusion": "failure"}, "conclusion='failure'"),
    ({"conclusion": "cancelled"}, "conclusion='cancelled'"),
    ({"conclusion": "timed_out"}, "conclusion='timed_out'"),
], ids=["failure", "cancelled-unsuperseded", "timed-out"])
def test_one_run_m6_a_red_full_run_beside_a_full_green_refuses_in_either_order(monkeypatch, reader, order, bad, shown):
    """M6: one certifying run never stops the judging. The cancelled run was created after the
    green one, so no success supersedes it."""
    green, red = sk(101, "2026-10-25T10:01:00Z"), sk(102, "2026-10-25T10:02:00Z", **bad)
    runs = [red, green] if order == "bad-first" else [green, red]
    jobs = {101: FULL, 102: FULL}
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs)
    assert outcome == E_REFUSED + f"workflow run 102 status='completed' {shown}"
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == ("refused", "run 102 (Skills CI) status=completed " + shown.replace("'", ""), []), verdict


@pytest.mark.parametrize("status", ["in_progress", "queued", "waiting", "requested", "pending"])
@pytest.mark.parametrize("created", [BEFORE_READY_RUN, "2026-10-25T10:02:00Z"], ids=["before-ready", "after-ready"])
def test_one_run_m7_a_run_in_flight_beside_an_older_full_green_is_not_yet(monkeypatch, reader, status, created):
    """M7: wait on every in-flight run of the head, even one created before READY."""
    runs = [sk(102, created, status=status, conclusion=None), sk(101, "2026-10-25T08:00:00Z")]
    jobs = {101: FULL}
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs)
    assert outcome == E_REFUSED + f"workflow run 102 status={status!r} conclusion=None"
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == ("not_yet", f"run 102 (Skills CI) status={status} conclusion=None", []), verdict


@pytest.mark.parametrize("status_fields,shown", [
    ({"status": "mystery"}, "'mystery'"),
    ({"status": None}, "None"),
    ({}, "None"),
], ids=["unknown", "null", "missing"])
def test_one_run_a_status_outside_the_in_flight_set_refuses_and_is_never_a_wait(monkeypatch, reader, status_fields, shown):
    """Fail closed: an unknown, null or absent status never becomes a wait."""
    candidate = sk(102, "2026-10-25T10:02:00Z", conclusion=None)
    candidate.pop("status")
    candidate.update(status_fields)
    runs = [candidate, sk(101, BEFORE_READY_RUN)]
    jobs = {101: FULL}
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs)
    assert outcome == E_REFUSED + f"workflow run 102 status={shown} conclusion=None"
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == ("refused", f"run 102 (Skills CI) status={status_fields.get('status')} conclusion=None", []), verdict


def oldest_anchor_problem(closed_at):
    return f"pull request #91 on head branch roll/fixture closed at or after the oldest run on its head ({closed_at})"


def closed_sibling(closed_at):
    return [SELF_PULL, {"number": 91, "state": "closed", "closed_at": closed_at, "head": {"ref": "roll/fixture"}}]


@pytest.mark.parametrize("closed_at,refuses", [
    ("2026-10-25T10:05:00Z", True),
    ("2026-10-25T10:01:00Z", True),
    ("2026-10-25T10:00:59Z", False),
], ids=["after-the-oldest-run", "at-the-oldest-run", "before-the-oldest-run"])
def test_one_run_m8_the_direct_path_anchors_the_sibling_check_on_the_oldest_bound_run(monkeypatch, closed_at, refuses):
    """M8: the full green (10:01) is the oldest bound run, the cheap run (10:10) the newest."""
    runs = [sk(102, "2026-10-25T10:10:00Z"), sk(101, "2026-10-25T10:01:00Z")]
    jobs = {101: FULL, 102: CHEAP}
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs, pulls=closed_sibling(closed_at))
    if refuses:
        assert verdict == ("refused", oldest_anchor_problem(closed_at), []), verdict
    else:
        assert verdict == ("green", "", [(SKILLS_YML, 101, "Skills CI")]), verdict


@pytest.mark.parametrize("closed_at,refuses", [
    ("2026-10-25T10:05:00Z", True),
    ("2026-10-25T10:01:00Z", True),
    ("2026-10-25T10:00:59Z", False),
], ids=["after-the-oldest-run", "at-the-oldest-run", "before-the-oldest-run"])
def test_one_run_m8_condition_e_anchors_the_supersession_proof_on_the_oldest_run(monkeypatch, reader, capsys,
                                                                                closed_at, refuses):
    """M8: the cancelled run (10:01) is the oldest, the cheap run (10:10) the newest. A sibling
    closed at or after the oldest run leaves the binding unproved, so the cancelled run refuses."""
    runs = [
        sk(103, "2026-10-25T10:10:00Z"),
        sk(102, "2026-10-25T10:02:00Z"),
        sk(101, "2026-10-25T10:01:00Z", conclusion="cancelled", updated_at="2026-10-25T10:02:20Z"),
    ]
    jobs = {102: FULL, 103: CHEAP}
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs, pulls=closed_sibling(closed_at))
    err = capsys.readouterr().err
    if refuses:
        assert outcome == E_REFUSED + "workflow run 101 status='completed' conclusion='cancelled'"
        assert unproved_line(oldest_anchor_problem(closed_at)) in err.splitlines(), err
    else:
        assert outcome == {SKILLS_YML: [102]}
        assert superseded_line(101, 102, SKILLS_YML, SHA) in err.splitlines(), err


# M9 (i): PR 1476's recorded CI twins, runs 44461947226 and 44461947251 on
# head ee00a4d: created the same second, both first attempts cancelled, both
# re-run to success. GitHub's run list reports each run's latest attempt
# (run_attempt 2) and its job list that attempt's twelve jobs, so the reader
# never reaches the tie: both runs certify and nothing is superseded. The ids,
# created_at, updated_at, attempts, conclusions and job names are the
# recorded ones; the head, branch and repository are this rig's.
RECORDED_1476_JOBS = [
    "launch-seat nested inherited-probe pass", "launch-seat test suite", "launch-seat test suite (pytest A)",
    "launch-seat test suite (pytest B)", "launchd-kit test suite", "launchd-kit test suite (macOS 2)",
    "launchd-kit test suite (portable 1/3)", "launchd-kit test suite (portable 2/3)",
    "launchd-kit test suite (portable 3/3)", "launchd-kit test suite (review 2/3)",
    "launchd-kit test suite (review 3/3)", "layer dependency check",
]
RECORDED_1476_RUNS = [
    (44461947226, "2026-11-19T04:58:41Z", "2026-11-19T05:25:51Z"),
    (44461947251, "2026-11-19T04:58:41Z", "2026-11-19T05:53:41Z"),
]


def test_one_run_m9_the_recorded_1476_twins_certify_through_their_latest_attempts(monkeypatch, reader, capsys):
    runs = [
        run(run_id, path=CI_YML, name="CI", created=created, updated_at=updated, run_attempt=2)
        for run_id, created, updated in RECORDED_1476_RUNS
    ]
    jobs = {run_id: [{"name": name, "conclusion": "success"} for name in RECORDED_1476_JOBS]
            for run_id, _, _ in RECORDED_1476_RUNS}
    required = {CI_YML: dict.fromkeys(RECORDED_1476_JOBS)}
    expected = {CI_YML: "CI"}
    outcome, reads = condition_e(monkeypatch, reader, runs, jobs, required=required, expected=expected)
    assert outcome == {CI_YML: [44461947226, 44461947251]}
    assert pulls_reads(reads) == []
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs, required=required, expected=expected)
    # The newest certifying run by (created_at, id): the higher id of the pair.
    assert verdict == ("green", "", [(CI_YML, 44461947251, "CI")]), verdict
    assert "superseded:" not in capsys.readouterr().err


SAME_SECOND = "2026-10-25T10:01:00Z"


@pytest.mark.parametrize("cancelled_id,success_id", [(101, 102), (102, 101)],
                         ids=["cancelled-lower-id", "cancelled-higher-id"])
def test_one_run_m9_a_same_second_pair_orders_by_run_id(monkeypatch, reader, capsys, cancelled_id, success_id):
    """M9 (ii): a cancelled run and a success of one workflow created in one second. The
    success with the higher id was created after the cancelled run and supersedes it; with
    the lower id it was not, and the cancelled run stays red (rule 6 is not widened)."""
    runs = [
        sk(success_id, SAME_SECOND),
        sk(cancelled_id, SAME_SECOND, conclusion="cancelled", updated_at="2026-10-25T10:02:20Z"),
    ]
    jobs = {success_id: FULL}
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs)
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    err = capsys.readouterr().err
    if cancelled_id < success_id:
        assert supersessions(reader, runs) == [(cancelled_id, success_id)]
        assert outcome == {SKILLS_YML: [success_id]}
        assert verdict == ("green", "", [(SKILLS_YML, success_id, "Skills CI")]), verdict
        assert superseded_line(cancelled_id, success_id, SKILLS_YML, SHA) in err.splitlines(), err
    else:
        assert supersessions(reader, runs) == []
        assert outcome == E_REFUSED + f"workflow run {cancelled_id} status='completed' conclusion='cancelled'"
        assert verdict == (
            "refused", f"run {cancelled_id} (Skills CI) status=completed conclusion=cancelled", [],
        ), verdict
        assert "superseded:" not in err


@pytest.mark.parametrize("cheap_id,full_id,pairs", [(101, 102, [(101, 102)]), (102, 101, [])],
                         ids=["cheap-lower-id", "cheap-higher-id"])
def test_one_run_superseded_skipped_orders_a_same_second_pair_by_run_id(monkeypatch, reader, cheap_id, full_id, pairs):
    """Clause 5 with the same tie: a full success created in the cheap run's second supersedes it
    only with the higher id."""
    runs = [sk(cheap_id, SAME_SECOND), sk(full_id, SAME_SECOND)]
    jobs = {cheap_id: PATH_FILTERED, full_id: FULL}
    one_run_reads(monkeypatch, reader, runs, jobs)
    found = [(k["id"], s["id"]) for k, s in reader.superseded_skipped(runs, BIND, URL_REPO)]
    assert found == pairs


@pytest.mark.parametrize("with_older_full_green", [False, True], ids=["alone", "beside-an-older-full-green"])
def test_one_run_m10_a_skipped_admitting_step_refuses_even_beside_an_older_full_green(monkeypatch, reader,
                                                                                       with_older_full_green):
    """M10: every job succeeded but the admitting step was skipped. It is no cheap run (no
    required job was skipped), so it is red, and an older full green does not hide it."""
    runs = [sk(102, "2026-10-25T10:02:00Z")] + ([sk(101, BEFORE_READY_RUN)] if with_older_full_green else [])
    jobs = {101: FULL, 102: SKIPPED_ADMISSION}
    outcome, _ = condition_e(monkeypatch, reader, runs, jobs)
    assert outcome == E_REFUSED + admission_reason(102)
    verdict, _ = one_run_verdict(monkeypatch, runs, jobs)
    assert verdict == (
        "refused", f"run 102 (Skills CI) job {LINTS} step {ADMISSION_STEP!r} conclusion=skipped", [],
    ), verdict


def window_reads(monkeypatch, reader, runs, jobs):
    """The train's reads: READY is 10:00, as the train's own READY reader would give it."""
    reads = one_run_reads(monkeypatch, reader, runs, jobs)
    monkeypatch.setattr(
        reader, "_ready_time",
        lambda slug, number: datetime.datetime(2026, 10, 25, 10, 0, tzinfo=datetime.timezone.utc),
    )
    return reads


def test_one_run_the_train_window_still_counts_only_runs_after_ready(monkeypatch, reader):
    """ready_window (train L5 and L6): a full green before READY is not counted, as before."""
    window_reads(monkeypatch, reader, [sk(101, BEFORE_READY_RUN)], {101: FULL})
    with pytest.raises(reader.Refusal) as raised:
        reader.post_ready_runs_green(URL_REPO, 7, SHA, SKILLS_REQUIRED, ONE_RUN_EXPECTED, ready_window=True)
    assert str(raised.value) == E_REFUSED + f"no workflow run on {SHA} was created after READY"


def test_one_run_the_train_window_has_no_neutral_class(monkeypatch, reader):
    """ready_window: a cheap run after READY refuses beside a full green, as before."""
    runs = [sk(102, "2026-10-25T10:02:00Z"), sk(101, "2026-10-25T10:01:00Z")]
    window_reads(monkeypatch, reader, runs, {101: FULL, 102: CHEAP})
    with pytest.raises(reader.Refusal) as raised:
        reader.post_ready_runs_green(URL_REPO, 7, SHA, SKILLS_REQUIRED, ONE_RUN_EXPECTED, ready_window=True)
    assert str(raised.value) == E_REFUSED + f"workflow run 102 job {SUITE_3} conclusion='skipped'"


def test_one_run_a1_end_to_end_a_full_green_created_before_ready_merges(rig):
    """A1: the only bound run was created before READY, and the run check passes."""
    rig.both()
    result = runs_check(rig, extra_env={"GH_RUN_CREATED_AT": BEFORE_READY_RUN})
    verb_ok(result)
    assert ready_reads(rig) == []


@pytest.mark.parametrize("status,output,reason", [
    (1, "", "merge_pr_decisions_unreviewed A"),
    (2, "", "merge_pr_decisions_guard_failed A"),
    (3, "", "merge_pr_decisions_guard_failed A"),
    (0, "", "merge_pr_decisions_guard_failed A"),
    (0, "DECISIONS: one\nDECISIONS: two", "merge_pr_decisions_guard_failed A"),
])
def test_decisions_guard_refuses_before_record_or_merge(rig, status, output, reason):
    body = f"printf '%s\\n' {shlex.quote(output)}; echo row_item_not_found A >&2; exit {status}"
    row_item_stub(rig, body, proposal=None)
    result = decisions_check(rig, "A")
    verb_refused(result, reason)
    if status == 1:
        assert ": row_item_not_found A" in result.stdout


def test_decisions_guard_uses_the_approved_head_and_all_items(rig):
    row_item_stub(rig, proposal='echo "DECISIONS: reviewed"')
    verb_ok(decisions_check(rig, "A,B"))
    assert row_item_calls(rig, reads=True) == [
        ["decisions-show", row, "--head", SHA, "--harness", "merge-pr", "--agent", "merge-pr"]
        for row in ("A", "B")
    ]


@pytest.mark.parametrize("missing", [False, True])
def test_decisions_guard_carry_needs_identical_proposal(rig, missing):
    carried = OTHER
    other = "exit 1" if missing else 'echo "DECISIONS: different value"'
    row_item_stub(rig, proposal=f'if [ "$4" = {shlex.quote(carried)} ]; then {other}; '
                  'else echo "DECISIONS: approved value"; fi')
    result = decisions_check(rig, "A", carried=carried)
    verb_refused(result, "merge_pr_decisions_carry_mismatch A")


def test_decisions_guard_second_item_failure_stops_merge(rig):
    row_item_stub(rig, proposal='if [ "$2" = B ]; then exit 1; fi\n'
                  'echo "DECISIONS: reviewed"')
    verb_refused(decisions_check(rig, "A,B"), "merge_pr_decisions_unreviewed B")


@pytest.mark.parametrize("missing", [False, True], ids=["timeout", "missing-helper"])
def test_decisions_guard_helper_failure_is_named(rig, missing):
    if not missing:
        row_item_stub(rig, proposal="sleep 15 &\nwait")
    result = decisions_check(rig, "A", extra_env={"MERGE_PR_DECISIONS_READ_TIMEOUT": "5"})
    verb_refused(result, "merge_pr_decisions_guard_failed A")
    assert ("No such file" if missing else "TimeoutExpired") in result.stdout


# Immutable oracle: never use a moving tracking ref or a production copy of
# the old reader. These fixtures exercise only the extraction, not entry policy.
DECISIONS_BASE = "987f6a1ace130b582d22046d73b90c3b15dbd079"
DECISIONS_MODULE = SCRIPT.parent / "merge_pr_decisions.py"
# scripts/merge-pr.sh at DECISIONS_BASE, carried as text: a depth-one checkout has no such commit.
DECISIONS_BASE_BLOB = "25fdab06b60bd8d4752ad66f37e90e858a58c25f"
DECISIONS_BASE_SOURCE = r"""#!/usr/bin/env bash
# scripts/merge-pr.sh — squash-merge one pull request only when its head is the
# commit given AND the review runner's receipt store proves both model families
# covered it: normally with two receipts on that commit, or by carrying one
# family's earlier clean approval across fixes that did not touch its reviewed
# files while the other family cleanly re-reviewed the complete delta. An open
# BUG still needs the PR body's waiver line. One family is enough only when
# every changed path is docs-tier, matches the fixed record-only allow-list and
# has a Claude-family receipt; those are marked `single_family_docs` and
# require a GPT-family batch pass at session close. One family is also enough
# on the Sol refusal pair (owner election of 2026-11-20): the store records
# two cyber_policy refusals of the Sol review on the head, the original
# brief's run then the rephrased brief's, the Claude-family receipt is clean,
# and the PR body carries the line `review_receipts.py sol-refused-line`
# derives; those are marked `sol_refused`, on the direct path only (below).
#
#   merge-pr.sh <PR URL> <full 40-hex sha> --receipts DIR [--train MANIFEST] [--items ID[,ID]]
#
# The sha is a literal argument. DIR is the store `scripts/review run` writes,
# `<scratch>/receipts`; nothing is guessed, and a symlink inside DIR refuses
# by name. The receipt store is checked first, by `review_receipts.py store`,
# before the URL or sha is read: it refuses a store that overlaps a
# lane-writable, temp or Claude sandbox write root the reader can name, a
# missing or unreadable index, and any receipt file the index does not name at
# its path and sha256 or that has a second link. Pass the store
# `scripts/review run` wrote, never a copy or hand-built one; the runner
# refuses, before any lane launches, a scratch under a temp root this check
# refuses (its default under $TMPDIR included), so give it a durable
# --scratch or REVIEW_SCRATCH.
# A waiver is a PR-body line `Waiver: <repo-relative-path>:<line> — <reason>`
# (path with no leading slash, no `..` segment, no whitespace; positive line;
# reason of at least 20 characters); it lifts only an open-BUG refusal, never a
# missing, stale, unparseable or one-family refusal. Anything else is no waiver.
# A receipt written under the review severity rubric (`severity_rubric` v2)
# sorts its BUGs into block, harden and nit cells; only block findings count as
# open BUGs. Every distinct harden finding, this round's and every earlier
# round's carried one that no later round of its lane confirmed fixed (the
# receipt's `resolved_carried`), needs its own PR-body line
# `Hardening: <repo-relative-path>:<line> — <ticket>[ (alias <ALIAS>)]`, at
# exactly the finding's path and line (the waiver's path rules), the ticket a
# roadmap id such as EOR64 or an issue `#12` or `owner/repo#12`, then nothing
# but an optional ` (alias <ALIAS>)` (one `[A-Za-z][A-Za-z0-9-]*` token; it is
# never recorded or compared), and never this
# pull request itself, `#<number>` or this repository's `<owner>/<repo>#<number>`
# in any case (harden_self_referential_ticket). A Hardening
# line lifts only harden findings: it never lifts an open-BUG refusal, and a
# waiver never satisfies a harden finding. The reader runs the block check
# first, then the Hardening check, on both state reads. merge-pr.sh does not
# read the body itself, and the reader's grammar is the only one: a
# harden_without_hardening_line refusal is followed by one more stderr line,
# `merge-pr: hint: ...`, saying that a harden fixed in a commit (a "folded in
# <commit>" note) clears only through `review settle`, a settle of its lane
# naming it fixed, and that the line the gate accepts is the Hardening line
# above. The hint is not part of the logged reason and never lifts a refusal.
# Families are recognised only from anchored ids (claude-*, gpt-*); a receipt
# naming its lane must carry that lane's family.
#
# Every counted receipt must reach the review tier the pull request's own
# files need, read at merge time from GitHub's comparison of the first state
# read's base commit and head commit (`compare/<baseRefOid>...<headRefOid>`),
# the same comparison the review runner tiers the reviewed head by; a tiered
# receipt must also name that list's digest. A list at the comparison's
# 300-file cap, or one that does not list changedFiles files, refuses. The pull request
# must be based on the repository's default branch: retarget a stacked pull
# request first.
#
# The receipt reader is scripts/review_receipts.py, shared with
# scripts/apply-reviewed-patch.sh so both gated commands read receipts alike.
# A stale-head refusal, or a one-family current head with the runner's receipt
# grammar for a possible fix delta, may use the fail-closed proof fallback. For
# a fix delta, family F's clean approval A carries only when A remains on the
# first-parent chain, family G cleanly approved H at the required tier, G's
# immediately preceding enforced round proves its --base is A or a later chain
# commit, and no non-CI9 merge commit from A through H touched a path F reviewed.
# `receipt_carry_forward_reviewed_file_touched` names the first overlap. The
# reader proves each candidate approved head nearest-first and names the nearest
# whose proof holds; when none holds, it refuses with the nearest candidate's
# reason. The
# proof then applies the existing approved and pinned patches, disjoint base
# paths (or, on a path both changed, hunks that neither overlap nor touch and
# a PR change moved only by the base's own line shifts: review_receipts.py's
# rule (B)), exact merge trees, first-parent chain
# and post-READY jobs (each job the review runner treats as required succeeded,
# Skills CI's admitting lint job and its admission step included; any other
# succeeded or was skipped) must all pass by name. READY is the latest
# ready_for_review event; a pull request whose timeline, read both before and
# after its own record, has no ready_for_review and no convert_to_draft event
# and whose record reads non-draft was opened non-draft, so its creation time
# is READY. Any other pull request without a ready_for_review event refuses.
# In a repository with no workflow file at the head (`.github/workflows`
# absent from the fetched head's tree, or holding no `*.yml`/`*.yaml` file),
# there is no run to read: condition (e) is then met by the pull request's
# files being byte-identical at the approved head and the head and by a clean
# `git merge-tree` of the head and the base, and the line reads
# `conditions=a,b,c,d,e-noci`. A repository with any workflow file keeps the
# post-READY runs as its condition (e). The approved head may also be a
# single-family docs approval (the gate's one-family exception at that head,
# on the current file list): its line ends ` single_family_docs`, both reads
# must agree on that suffix and on the conditions, and the merge writes the
# single_family_docs intent line below as the direct path does.
# A carry whose fix chain touched a path the carried family reviewed may still
# carry through the delta carry (review_receipts.py's docstring, clauses 1-9):
# a GPT-family approval A crosses a fix chain that is docs-only or test-only
# when Claude cleanly re-reviewed the new head H at round 2 or later and both
# families cleanly approved A. Its line ends ` carry_delta=docs carried=<A>` or
# ` carry_delta=tests carried=<A>`, never together with ` single_family_docs`,
# and both reads must name the same kind and the same carried head. Before the
# merge call it appends one line, `merge-pr: carry_delta=<kind> <PR URL>
# head=<sha> approved=<H> carried=<A>`, to
# `<canonical-receipt-store-parent>/carry-delta-merges.log`, and refuses
# carry_delta_log_unwritable, merging nothing, when that append fails. Nothing
# removes or rewrites a line, so a rerun after a failed merge call appends
# another one and a line may name a head that did not merge. The reviewed-head
# record's path stays `unrelated`.
# The reads, in order: the pull request's state (one GraphQL query, kept in a
# private temp file), the comparison's file list, the receipt checks against
# both, a second list of the same comparison, the same state query again, and
# last the base check below, just before the merge call. That final state read
# must equal the first on every field (default branch, head, base name and
# OID, state, draft flag, whole body, changedFiles), the second list must hash
# like the first, and the whole gate runs again on the final state read, the
# second list and the store.
#
# No lock, no serialization: the only guard against a moved head is
# `gh pr merge --match-head-commit`, whose refusal propagates as its exit code.
# GitHub's merge takes an expected head and no expected base, so the final
# state read narrows, but cannot close, the window in which a base change
# goes unseen: a retarget, a default-branch change, a main move or a body edit
# that lands after the final read and before GitHub merges is not detected.
#
# The base branch's current tip must already be in the pinned head:
# scripts/base_in_head.py reads `compare/<base branch>...<sha>` right before
# the merge call and refuses base_not_in_head unless GitHub reports the head
# is not behind (behind_by 0), and refuses by name on any failed or
# unexpected read. A pull request's CI tests a merge of its head into the base
# as it stood when the run was created, and a rerun keeps that merge, so a
# green run says nothing about the merge once the base has moved; when the
# tip is in the head, every run on that head tested the tree that merges. The
# PR's baseRefOid is not used here: GitHub does not advance it when the base
# branch moves. The same window applies: the base branch can still move
# between this read and GitHub's merge, and that move is not detected.
#
# On the direct path (the final gate's plain `ok`, `ok single_family_docs` or
# `ok sol_refused`, without --train), after the recheck and before the base check, the pinned
# head needs a run of its own (stage `ci`): scripts/merge_pr_runs.py fetches
# the head by exact OID and has the receipt reader's condition (e) read its
# post-READY runs, keeping only runs bound to this pull request by their
# trigger fields (event pull_request, the head, its headRefName and
# headRepository, which must be this repository, and this repository), and
# refuses `unchecked_head: <reason>` unless every workflow the pull request's
# paths select has a green one; a head whose only runs were skipped, created
# before READY, push runs or another branch's refuses, naming the run. The
# head branch must be this pull request's alone: another pull request on it
# that is open, or was closed after READY, refuses. The identity read made
# with read 1 asks for headRepository and headRefOid too, and is made again
# just before the check; a rename or a moved head between the two refuses. A
# head with no workflow file refuses `unchecked_head: no workflow file at
# <sha>`, and any read the check cannot make refuses. The unrelated-update
# fallback proves (e) itself, and a train member proves L5 and L6, so neither
# runs this check.
#
# Before the merge call, a `single_family_docs` merge appends one intent line,
# `merge-pr: single_family_docs <PR URL> head=<sha>`, to
# `<canonical-receipt-store-parent>/single-family-docs-merges.log`, and refuses
# single_family_log_unwritable, merging nothing, when that append fails. That
# merge-pr-owned log is the session-close required set. Nothing removes,
# rewrites or confirms a line, so it may name a head that did not merge; the
# close batch then covers that head too. A merge train member whose store is
# not the train's home store never takes that path: this run passes its own
# single-family decision to the train reader (--single-family-docs), which
# refuses it (train_member_single_family_cross_store) before this log is
# written.
#
# A `sol_refused` approval merges on the direct path only: read 1's gate line
# ends ` sol_refused` and the recheck prints `ok sol_refused`, or it refuses
# sol_refused_reads_disagree. A run whose first read went through the
# unrelated-update fallback refuses sol_refused_unrelated_refused, and
# --train refuses sol_refused_train_refused, all three after the recheck and
# before any train, CI or base read.
# Before the merge call it appends one intent line,
# `merge-pr: sol_refused <PR URL> head=<sha>`, to
# `<canonical-receipt-store-parent>/sol-refused-merges.log`, and refuses
# sol_refused_log_unwritable, merging nothing, when that append fails. Like
# the one-family docs log, nothing removes, rewrites or confirms a line.
#
# Before every merge call (stage `reviewed_head_log`, after the intent log
# and before the train record), one record of the head the final gate
# approved is appended to the merge-pr-owned, append-only log
# `<receipts>/reviewed-heads.log`, inside the receipt store, by
# `review_receipts.py reviewed-head-record`:
# `reviewed-head v1 attempt=<id> repo=<owner>/<repo> pr=<N> head=<sha>
# approved=<A> path=<direct|unrelated|train>`. <id> is a fresh 32-hex attempt
# id, and <A> is the final gate's own approval, ${gate_approved:-$sha}: the
# merged head for a direct `ok`, else the approved head of the recheck's
# `ok unrelated` line, never a train member's manifest head or update head
# and never the train line's reviewed=. path is `train` with --train, else
# `unrelated` when the gate approved another head, else `direct`. The writer
# derives the log from the store and holds it to the store check, so a lane
# cannot write it any more than it can write a receipt; the store's residual
# (review_receipts.py's docstring, lines 34-48, a hardlink made, used and
# removed before the reader runs included) is the log's, unchanged. The
# record is fsynced before the call; a write that fails, or a writer line
# other than `ok attempt=<id>`, refuses (reviewed_head_log_unwritable, or
# evaluator_failed) and merges nothing. The merge call carries the id as its
# whole squash body, `--body "Merge-Attempt: <id>"`, so GitHub's merge commit
# names the one attempt that merged; the subject stays GitHub's default.
# Nothing is written after the merge call, and nothing removes a record: a
# failed or interrupted attempt leaves an orphan no merge commit names.
# `review_receipts.py reviewed-head <receipts> <PR URL>` reads the merged
# pull request's head and merge commit from GitHub and prints that record's
# approved head (exit 0), `reviewed_head_none` (exit 3) for a merge commit
# with no Merge-Attempt line (a merge made before this log, or any other way
# than this script, except the READ-AND-PLANT residual its docstring names),
# or a refusal by name (exit 2); a rerun after any stop re-derives it.
#
# Each unrelated-update fallback outcome, accepted or refused (with its
# condition letter and reason) at the first check or the recheck, is appended
# as one JSON line to $MERGE_PR_FALLBACK_LOG, by default
# $HOME/.local/state/merge-pr/unrelated-fallback.jsonl. The log only measures
# how often the fallback refuses: a line that cannot be written is dropped and
# no outcome changes.
#
# Every refusal (`merge-pr: refused: ...`) is also appended as one JSON line
# `{time, repo, pr, head, reason, stage}` to $MERGE_PR_REFUSAL_LOG, by default
# $HOME/.local/state/merge-pr/refusals.jsonl, and a confirmed merge as
# `{time, repo, pr, head, outcome: "merged"}`. repo is the URL's owner/repo,
# pr its number and head the pinned sha, each null until this run has
# validated it. stage is the phase of the read order above the refusal fired
# in: store, arguments, temp_files, first_read (read 1, the first list and
# the identity read), gate, final_read (the second list and the final state
# read), recheck, decisions_guard, ci (the direct path's run check), train, base_in_head,
# intent_log, reviewed_head_log or train_record. The same rule as the
# fallback log holds: a line
# that cannot be written is dropped and no outcome or output changes.
#
# A merge train's own pull request never merges. After read 1 and its file
# list, and before the receipt gate, one more GraphQL read (PR_IDENTITY_QUERY:
# the head branch and every label) refuses train_pr_never_merges when the head
# branch starts with `train/` or the pull request carries the `train` label,
# with or without --train; a read that fails or does not parse refuses
# pr_identity_unreadable.
#
# --train MANIFEST lands one member of a merge train, the
# `<train scratch>/trains/<id>/train.json` scripts/train-pr.sh wrote in the
# merging seat's scratch, at the head and with the store `train-pr.sh land`
# printed: the member's own store, which the manifest records and the train
# head's `Train-Stores:` trailer binds. Everything above runs
# as without it, in the same order, with these differences. The
# unrelated-update proof runs with --train: conditions (a)-(d) unchanged, and
# condition (e) is the train certificate instead, so it prints
# `conditions=a,b,c,d,train`, which is accepted only with --train. After the
# recheck and before the base check, `review_receipts.py train` proves the
# certificate on the final state read (stage `train`). It is given the final
# gate's own result, the values the intent-log write and the merge call act
# on, never re-read: --approved, the head that gate approved (the merged head
# when the gate's last line was its direct `ok`, else the approved head its
# `ok unrelated` line names), and --single-family-docs exactly when that
# approval is single-family docs. The reader refuses an approval other than
# the one the train recorded (train_member_approval_changed) and a
# single-family docs approval outside the train's home store
# (train_member_single_family_cross_store). L1 the manifest is an
# open train that records this store for this pull request and names it at
# this head in its turn
# (every member before it landed or left); L2 the base branch is where the
# train's previous landing left it; L3 no completed run on a landed member has
# a failed job; L4 the head's tree is the member's predicted tree, and an
# update head's parents are exactly (reviewed head, tip); L5 the train pull
# request is open, not a draft and on the default branch, its head's tree is
# the train's final tree, and its post-READY runs pass condition (e) from
# every workflow the train's paths select; L6 the member's own post-READY
# runs on its reviewed head pass condition (e) from every workflow its paths
# select, and no completed run on an update head failed (a cancelled or
# unfinished one is ignored); L7 GitHub reads the pull request MERGEABLE
# (UNKNOWN refuses; run the same call again). The base check then runs as
# above. After the one-family intent log, the manifest's state is set to
# `landing` (stage `train_record`); then the merge and its MERGED
# confirmation. L8 then reads the base branch's tip again: its tree must be
# the member's predicted tree, and its one parent the tip the member landed
# on (the manifest's main, or the previous member's landing). On success the
# manifest records the member's
# `landed` tip and `<train scratch>/trains.log` gains one line,
# `merge-pr: train #<T> member <i>/<N> <url> head=<sha> landed=<tip> tree=<tree>`,
# and the digest line ends ` train=#<T> <i>/<N>`. A mismatch, a failed read or
# an unwritable log sets the manifest's state to `halted` with its
# halt_reason, prints `merge-pr: merged <url> head=<sha>, then the train
# halted: <reason>` and exits 5; the merge stands, nothing is undone.
# From the merge call on, a --train run that would end without MERGED
# confirmed (the merge call exits nonzero, the confirming read fails or does
# not read MERGED, or the run ends any other way before L8 is done, through
# the EXIT trap) first runs `review_receipts.py train-unconfirmed` with that
# stage (train_merge_call_failed, train_merge_unconfirmed,
# train_merge_not_merged or train_landed_interrupted). When GitHub reads the
# pull request MERGED and the base branch's tip has the member's predicted
# tree and, as its one parent, the tip the member landed on, L8 records the
# landing as above and the run goes on to the digest line. Otherwise the
# manifest's state is set to `halted` with the halt_reason
# `<stage> member=<i> pr=#<N>: <detail>`, trains.log gains one line,
# `merge-pr: the train halted: <reason>` is printed and the run exits with
# the code it has without --train. `scripts/train-pr.sh abort` releases a
# halted train.
#
# --items ID[,ID] names the rows whose ledger items this merge closes. The
# value is one comma-separated list of row ids, each in scripts/row_item.py's
# row-id grammar: LABEL_RE as a full match, no `rm-` prefix in any case, and
# no round suffix (ROUND_END_RE or ROUND_FIX_RE anywhere in it). Nothing is
# trimmed. An empty element, a malformed id and an exact repeat of an earlier
# id refuse items_element_empty, items_id_invalid and items_id_duplicate at
# stage `arguments`, after the URL and sha checks and before any GitHub read;
# a second --items, or one with no value, is a usage error.
# Before recording or merging, every id must hold a proposal at the final
# gate-approved head (`decisions-show --head`). A carried head must hold the
# same value. A missing proposal refuses merge_pr_decisions_unreviewed;
# any other read failure refuses merge_pr_decisions_guard_failed, and a
# different or absent carried proposal refuses merge_pr_decisions_carry_mismatch.
# These pre-merge reads use 30 s bounds and fail closed at decisions_guard.
# The ledger is written only after MERGED is read for the pinned head, at two points: after
# the digest line, and on the train's L8 halt path just before exit 5. For each
# id, in the order given, `row-item.sh close <id> --pr <url> --why "merged
# by merge-pr.sh at head <sha>"` runs with `--harness $LEDGER_HARNESS`
# (`merge-pr` when unset or empty) and `--agent merge-pr`. Merge never adds
# a PR link: the one PR-linked item was admitted before its first review.
# Each call gets 3 s, then its whole process group is killed.
# Every call prints one stderr line: `merge-pr: items: <verb> <id> (<status>)`,
# or a finding, items_loop_managed, items_write_failed or items_write_timeout,
# each failure ending with a `rerun: row-item.sh ...` hint (a written= or
# no-op status that comes with any stderr is items_write_failed); a missing
# row-item.sh prints items_helper_missing once and makes no call. A confirmed
# merge without --items prints one finding at the same two points,
# items_omitted. No post-merge ledger outcome changes the exit code or stdout, and no
# refusal or unconfirmed path writes the ledger or prints any of these lines.
# The write ignores SIGINT; a signal sent to merge-pr.sh itself from outside
# still ends it as before.
#
# The temp files are removed on every exit; one that cannot be made refuses
# temp_file_unavailable.
# Once GitHub reads the pull request MERGED, no stderr line can end the run:
# the reconciled-landing line, the train-halted lines (after the merge call
# and in the EXIT trap) and the items lines are each written as record_items
# writes items_omitted, in a subshell that ignores SIGPIPE, its status
# ignored, so a closed stderr changes neither stdout nor the exit code.
#
# Exit 0 merged (the merge digest, preceded by one unrelated-update acceptance
# line only on that path); 2 refused before any merge; 5 merged as a train
# member and then the train halted; any other nonzero is gh's own exit code or
# a failed MERGED confirmation (4).
set -euo pipefail

# Both texts are review_receipts.COMPARE_FILES_JQ and PR_STATE_QUERY, verbatim.
COMPARE_FILES_JQ='.files[] | [.filename, .previous_filename] | tojson'
PR_STATE_QUERY='query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){defaultBranchRef{name} pullRequest(number:$number){headRefOid baseRefName baseRefOid state isDraft body changedFiles}}}'
# review_receipts.PR_IDENTITY_QUERY, plus the head repository and head OID
# the direct path's run check pins (headRepository{nameWithOwner} headRefOid,
# after the reader's fields; the reader's identity check ignores them).
PR_IDENTITY_QUERY='query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){pullRequest(number:$number){headRefName labels(first:100){totalCount nodes{name}} headRepository{nameWithOwner} headRefOid}}}'
# The hint printed under a harden_without_hardening_line refusal.
HARDEN_HINT='a harden finding fixed in a commit clears only through `review settle` (a settle of its lane naming it fixed); a "folded in <commit>" note is no Hardening line, and the line the gate accepts reads Hardening: <repo-relative-path>:<line> — <ticket>'

usage() {
  echo "usage: merge-pr.sh <PR URL> <full sha> --receipts DIR [--train MANIFEST] [--items ID[,ID]]" >&2
}

refuse() {
  echo "merge-pr: refused: $1" >&2
  case "$1" in
    harden_without_hardening_line:*) echo "merge-pr: hint: $HARDEN_HINT" >&2 ;;
  esac
  log_refusal refused "$1"
  exit 2
}

fallback_log="${MERGE_PR_FALLBACK_LOG:-${HOME:+$HOME/.local/state/merge-pr/unrelated-fallback.jsonl}}"
refusal_log="${MERGE_PR_REFUSAL_LOG:-${HOME:+$HOME/.local/state/merge-pr/refusals.jsonl}}"
single_family_log=""
sol_refused_log=""
# What the refusal log names: each is empty (logged as null) until this run
# has validated it, so a line never carries a guess. refusal_stage names the
# phase of the header's read order a refusal fired in, set as each phase starts.
log_repo=""
log_pr=""
log_head=""
refusal_stage="store"

# log_refusal refused <reason> | log_refusal merged
# One JSON line per refusal, and one per confirmed merge so a retry pairs with
# its outcome. Like log_fallback, it only measures: a line that cannot be
# written (no HOME, an unwritable or non-directory parent, a path that is a
# directory, a symlink, a fifo with no reader, a full disk) is dropped, and no
# exit code, output or decision changes. The code is an argument, not a
# here-document, so a refusal with no usable TMPDIR still logs.
# The writer never shortens the log. It writes the whole record, looping on
# partial writes; on a failure it cannot finish past (a short write, an OSError
# such as EFBIG past a file-size limit) it stops and leaves the fragment. Before
# writing, it reads the log's last byte: if the log is not empty and does not
# end in a newline, an earlier writer left a torn tail, and this record is
# written after a newline so it starts on its own line. The trade-off: a torn
# fragment can remain as one unparseable line, but no other writer's record is
# ever lost, including one from a writer that skips the lock (an older copy of
# this code, say), which a rollback could have cut away. SIGXFSZ is ignored in
# the writer, so a file-size limit fails the write rather than killing it; the
# writer is a child process, so the signal could never reach this shell.
# Appenders take a non-blocking flock on the log and drop their line when it is
# busy. The log is opened read-write so the last byte can be read with pread on
# the same descriptor. Only a regular file is written.
REFUSAL_LOG_PY='import datetime, fcntl, json, os, re, signal, stat, sys
path, repo, pr, head, stage, outcome = sys.argv[1:7]
entry = {
    "time": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "repo": repo or None,
    "pr": int(pr) if re.fullmatch(r"[1-9][0-9]*", pr) else None,
    "head": head or None,
}
if outcome == "merged":
    entry["outcome"] = "merged"
else:
    entry["reason"] = sys.argv[7]
    entry["stage"] = stage
data = (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8")
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
handle = os.open(path, flags, 0o600)
try:
    if not stat.S_ISREG(os.fstat(handle).st_mode):
        raise OSError("not a regular file")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    # Nothing here ever shortens the log. A torn tail left by an earlier
    # writer is closed off with a newline, so this line starts on its own.
    size = os.fstat(handle).st_size
    if size and os.pread(handle, 1, size - 1) != b"\n":
        data = b"\n" + data
    done = 0
    while done < len(data):
        written = os.write(handle, data[done:])
        if written <= 0:
            raise OSError("short write")
        done += written
finally:
    os.close(handle)'
log_refusal() {
  [ -n "$refusal_log" ] || return 0
  python3 -I -c "$REFUSAL_LOG_PY" "$refusal_log" "$log_repo" "$log_pr" "$log_head" "$refusal_stage" "$@" </dev/null >/dev/null 2>&1 || true
}

# log_fallback <stage> <accepted|refused> <approved head or empty> <evaluator line>
log_fallback() {
  [ -n "$fallback_log" ] || return 0
  python3 -I - "$fallback_log" "$url" "$sha" "$@" >/dev/null 2>&1 <<'PY' || true
import datetime, json, os, re, sys
path, url, head, stage, outcome, approved, line = sys.argv[1:8]
match = re.match(r"unrelated_update_refused: ([a-e]) ", line)
accepted = re.search(r" conditions=([a-z,-]+) ", line)
entry = {
    "time": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "pr": url,
    "head": head,
    "stage": stage,
    "outcome": outcome,
    "approved": approved or None,
    "condition": match.group(1) if match else (
        (accepted.group(1) if accepted else "a,b,c,d,e") if outcome == "accepted" else None
    ),
    "reason": line,
}
os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
with open(path, "a", encoding="utf-8") as handle:
    handle.write(json.dumps(entry, sort_keys=True) + "\n")
PY
}

# The --items grammar: scripts/row_item.py's LABEL_RE, ROUND_END_RE and
# ROUND_FIX_RE, its check_row_id `rm-` rule and validate's round check, copied
# verbatim; a parity test holds the two copies equal. The grammar is checked
# without importing row_item.py; the proposal guard separately requires the helper.
# It prints `ok`, or the one refusal reason for the first bad element.
ITEMS_GRAMMAR_PY='import re, sys
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}")
ROUND_END_RE = re.compile(r"-r[0-9]+(fix|reviewfix|cifix)\Z", re.IGNORECASE)
ROUND_FIX_RE = re.compile(r"-fix-r[0-9]+", re.IGNORECASE)
seen = set()
for position, element in enumerate(sys.argv[1].split(","), 1):
    if element == "":
        print("items_element_empty: %d" % position)
        raise SystemExit(1)
    if (not LABEL_RE.fullmatch(element) or element[:3].lower() == "rm-"
            or ROUND_END_RE.search(element) or ROUND_FIX_RE.search(element)):
        print("items_id_invalid: " + element)
        raise SystemExit(1)
    if element in seen:
        print("items_id_duplicate: " + element)
        raise SystemExit(1)
    seen.add(element)
print("ok")'

# Read each proposal in its own bounded session; report a single named refusal.
DECISIONS_GUARD_PY='import os, signal, subprocess, sys
helper, items, approved, carried, harness = sys.argv[1:]


def show(item, head):
    argv = ["bash", helper, "decisions-show", item, "--head", head,
            "--harness", harness, "--agent", "merge-pr"]
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        return 2, "", type(exc).__name__
    try:
        out, err = proc.communicate(timeout=30)
    except BaseException as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        return 2, "", type(exc).__name__
    lines = out.decode("utf-8", "replace").splitlines()
    errors = err.decode("utf-8", "replace").splitlines()
    detail = (errors[0] if errors else "off-grammar proposal answer")[:300]
    if proc.returncode != 0:
        return proc.returncode, "", detail
    if len(lines) != 1 or not lines[0].startswith("DECISIONS: ") or not lines[0][11:]:
        return 2, "", detail
    return 0, lines[0], ""


for item in items.split(","):
    status, line, detail = show(item, approved)
    if status == 1:
        print(f"merge_pr_decisions_unreviewed {item} head={approved}: {detail}")
        raise SystemExit(2)
    if status != 0:
        print(f"merge_pr_decisions_guard_failed {item}: {detail}")
        raise SystemExit(2)
    if carried:
        status, other, detail = show(item, carried)
        if status != 0 or other != line:
            print(f"merge_pr_decisions_carry_mismatch {item} approved={approved} carried={carried}")
            raise SystemExit(2)
print("ok")'

# The --items ledger write, run only after MERGED is confirmed. Each
# row-item.sh call runs in its own session with a 3 s bound; on timeout the
# whole group (row_item.py and its scripts/ledger children) is killed, which
# is safe because every ledger batch is one transaction and every event has
# an idempotency key. Every outcome is one stderr line, and the runner always
# exits 0: nothing here can change merge-pr.sh's exit code.
ITEMS_WRITE_PY='import os, shlex, signal, subprocess, sys
signal.signal(signal.SIGINT, signal.SIG_IGN)
signal.signal(signal.SIGPIPE, signal.SIG_IGN)
BOUND = 3


def say(line):
    try:
        os.write(2, (line + "\n").encode("utf-8", "replace"))
    except BaseException:
        pass


def first_line(data):
    lines = data.decode("utf-8", "replace").splitlines()
    return (lines[0] if lines else "")[:300]


def call(helper, verb, item, rest, harness, hint):
    argv = ["bash", helper, verb, item, *rest, "--harness", harness, "--agent", "merge-pr"]
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=BOUND)
    except BaseException as exc:
        # A timeout, or anything else: the whole group goes, never a lone PID.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
        if not isinstance(exc, subprocess.TimeoutExpired):
            raise
        say("merge-pr: finding: items_write_timeout %s %s: row-item %s did not finish in %ds; %s"
            % (verb, item, verb, BOUND, hint))
        return
    status_line = first_line(out)
    finding = first_line(err)
    if proc.returncode == 0 and status_line.startswith("row-item %s " % verb) and ": " in status_line:
        status = status_line.split(": ", 1)[1]
        if status == "finding row_item_loop_managed" and finding.startswith("row_item_loop_managed "):
            say("merge-pr: finding: items_loop_managed %s %s: %s" % (verb, item, finding))
            return
        # Only the loop-managed branch above takes stderr: a written= or
        # no-op status with any stderr is a failure, and its finding is shown.
        if status.startswith(("written=", "no-op ")) and not err:
            say("merge-pr: items: %s %s (%s)" % (verb, item, status))
            return
    say("merge-pr: finding: items_write_failed %s %s rc=%d: %s; %s"
        % (verb, item, proc.returncode, finding or status_line or "-", hint))


verb = item = "-"
try:
    helper, url, head, items, harness = sys.argv[1:6]
    if not os.path.isfile(helper):
        say("merge-pr: finding: items_helper_missing: " + helper)
    else:
        for item in items.split(","):
            verb = "close"
            rest = ["--pr", url, "--why", "merged by merge-pr.sh at head " + head]
            words = [verb, item, *rest, "--harness", harness, "--agent", "merge-pr"]
            hint = "rerun: row-item.sh " + " ".join(shlex.quote(word) for word in words)
            try:
                call(helper, verb, item, rest, harness, hint)
            except BaseException as exc:
                say("merge-pr: finding: items_write_failed %s %s runner: %s; %s"
                    % (verb, item, type(exc).__name__, hint))
except BaseException as exc:
    say("merge-pr: finding: items_write_failed %s %s runner: %s" % (verb, item, type(exc).__name__))
os._exit(0)'

# record_items: after a confirmed MERGED only. It writes the --items ledger
# closes, or prints the items_omitted finding; its status is never
# used (both call sites run `record_items || true`). The omission line is
# written in a subshell that ignores SIGPIPE, as the runner does, so a closed
# stderr cannot end the run after the merge.
record_items() {
  if [ -z "$items_given" ]; then
    ( trap '' PIPE; echo "merge-pr: finding: items_omitted: merged $url without --items; no ledger item was closed" >&2 ) || true
    return 0
  fi
  python3 -I -c "$ITEMS_WRITE_PY" "$here/row-item.sh" "$url" "$sha" "$items" "${LEDGER_HARNESS:-merge-pr}" </dev/null >/dev/null
}

url=""
sha=""
receipts=""
train_manifest=""
items=""
items_given=""
while [ $# -gt 0 ]; do
  case "$1" in
    --receipts)
      [ "$#" -ge 2 ] || { usage; exit 2; }
      receipts="$2"
      shift 2
      ;;
    --train)
      [ "$#" -ge 2 ] && [ -n "$2" ] && [ -z "$train_manifest" ] || { usage; exit 2; }
      train_manifest="$2"
      shift 2
      ;;
    --items)
      [ "$#" -ge 2 ] && [ -z "$items_given" ] || { usage; exit 2; }
      items="$2"
      items_given=1
      shift 2
      ;;
    -*)
      usage
      exit 2
      ;;
    *)
      if [ -z "$url" ]; then
        url="$1"
      elif [ -z "$sha" ]; then
        sha="$1"
      else
        usage
        exit 2
      fi
      shift
      ;;
  esac
done
[ -n "$url" ] && [ -n "$sha" ] && [ -n "$receipts" ] || { usage; exit 2; }

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
if ! reason="$(python3 -I "$here/review_receipts.py" store "$receipts")"; then
  refuse "${reason:-evaluator_failed}"
fi
if ! receipts="$(cd -P -- "$receipts" && pwd -P)"; then
  refuse "receipt_store_unresolvable: $receipts"
fi
single_family_log="$(dirname "$receipts")/single-family-docs-merges.log"
sol_refused_log="$(dirname "$receipts")/sol-refused-merges.log"
carry_delta_log="$(dirname "$receipts")/carry-delta-merges.log"

refusal_stage="arguments"
case "$url" in
  https://github.com/*/*/pull/*) ;;
  *) refuse "pr_url_invalid: $url" ;;
esac
if ! printf '%s' "$url" | grep -Eq '^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*$'; then
  refuse "pr_url_invalid: $url"
fi
slug="${url#https://github.com/}"
slug="${slug%/pull/*}"
owner="${slug%%/*}"
name="${slug#*/}"
number="${url##*/}"
log_repo="$owner/$name"
log_pr="$number"
if ! printf '%s' "$sha" | grep -Eq '^[0-9a-f]{40}$'; then
  refuse "sha_invalid: pass the full 40-hex commit"
fi
log_head="$sha"
# The --items value, checked before any GitHub read or merge.
if [ -n "$items_given" ]; then
  if ! reason="$(python3 -I -c "$ITEMS_GRAMMAR_PY" "$items")"; then
    refuse "${reason:-items_id_invalid: evaluator_failed}"
  fi
  [ "$reason" = "ok" ] || refuse "items_id_invalid: evaluator_failed: $reason"
fi

# The trap is set before the first temp file exists, over empty paths, so no
# exit leaves one behind.
files_path=""
recheck_path=""
state1_path=""
# Set from the merge call until L8 is done; an exit in between halts or reconciles the train.
train_pending=""
train_unconfirmed() {
  python3 -I "$here/review_receipts.py" train-unconfirmed "$sha" "$receipts" "$number" --manifest "$train_manifest" --owner "$owner" --repo "$name" --stage "$1"
}
cleanup() {
  if [ -n "$train_pending" ]; then
    pending_stage="$train_pending"
    train_pending=""
    pending_line="$(train_unconfirmed "$pending_stage")" || true
    if ! [[ "$pending_line" =~ ^ok\ landed= ]]; then
      ( trap '' PIPE; echo "merge-pr: the train halted: ${pending_line:-$pending_stage: evaluator_failed}" >&2 ) || true
    fi
  fi
  if [ -n "$files_path" ]; then rm -f -- "$files_path"; fi
  if [ -n "$recheck_path" ]; then rm -f -- "$recheck_path"; fi
  if [ -n "$state1_path" ]; then rm -f -- "$state1_path"; fi
}
trap cleanup EXIT
refusal_stage="temp_files"
temp_dir="${TMPDIR:-/tmp}"
files_path="$(mktemp "${temp_dir%/}/merge-pr.XXXXXXXX")" || refuse "temp_file_unavailable: mktemp failed"
recheck_path="$(mktemp "${temp_dir%/}/merge-pr.XXXXXXXX")" || refuse "temp_file_unavailable: mktemp failed"
state1_path="$(mktemp "${temp_dir%/}/merge-pr.XXXXXXXX")" || refuse "temp_file_unavailable: mktemp failed"

read_state() {
  gh api graphql -f query="$PR_STATE_QUERY" -f owner="$owner" -f name="$name" -F number="$number"
}

# No --paginate: the comparison's files are on its first page only.
read_files() {
  gh api --jq "$COMPARE_FILES_JQ" "$compare_endpoint"
}

# Read 1: its exact bytes are what the gate decides on and what the final
# read is compared with.
refusal_stage="first_read"
if ! read_state > "$state1_path"; then
  refuse "pr_view_failed"
fi
# Both lists are the comparison of read 1's base OID and head OID.
if ! compare_endpoint="$(python3 -I "$here/review_receipts.py" compare "$owner" "$name" < "$state1_path")"; then
  refuse "${compare_endpoint:-evaluator_failed}"
fi
if ! [[ "$compare_endpoint" =~ ^repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/compare/[0-9a-f]{40}\.\.\.[0-9a-f]{40}$ ]]; then
  refuse "evaluator_failed: $compare_endpoint"
fi
if ! read_files > "$files_path"; then
  refuse "pr_files_unresolved: compare_unreadable: gh api $compare_endpoint failed"
fi
# A merge train's own pull request never merges, with or without --train.
if ! identity_json="$(gh api graphql -f query="$PR_IDENTITY_QUERY" -f owner="$owner" -f name="$name" -F number="$number")"; then
  refuse "pr_identity_unreadable: gh api graphql failed"
fi
if ! reason="$(python3 -I "$here/review_receipts.py" identity <<<"$identity_json")"; then
  refuse "${reason:-evaluator_failed}"
fi
[ "$reason" = "ok" ] || refuse "evaluator_failed: $reason"

# With --train, condition (e) is the train certificate `train` proves below;
# without it, (e) is the post-READY runs, or `e-noci` at a head with no
# workflow file.
unrelated_conditions="a,b,c,d,e|a,b,c,d,e-noci"
[ -z "$train_manifest" ] || unrelated_conditions="a,b,c,d,train"
run_unrelated() {
  if [ -n "$train_manifest" ]; then
    python3 -I "$here/review_receipts.py" unrelated "$@" --train "$train_manifest"
  else
    python3 -I "$here/review_receipts.py" unrelated "$@"
  fi
}

approved_head=""
# Whether read 1's gate approved on the Sol refusal pair (` sol_refused`).
first_sol_refused=false
# The delta carry each read names (kind and carried head), empty for none.
first_suffix=""
first_carry_kind=""
first_carried=""
carry_kind=""
carried=""
refusal_stage="gate"
if ! reason="$(python3 -I "$here/review_receipts.py" merge "$sha" "$receipts" "$number" --files "$files_path" --owner "$owner" --repo "$name" < "$state1_path")"; then
  original_reason="${reason:-evaluator_failed}"
  if [[ "$original_reason" == receipt_stale_head:* ]]; then
    :
  elif [[ "$original_reason" == receipt_one_family_only:*carry_candidate=1* ]]; then
    :
  else
    refuse "$original_reason"
  fi
  if ! reason="$(run_unrelated "$sha" "$receipts" "$number" --files "$files_path" --owner "$owner" --repo "$name" < "$state1_path")"; then
    printf '%s\n' "${reason:-unrelated_update_refused: a evaluator_failed}" >&2
    log_fallback first refused "" "${reason:-unrelated_update_refused: a evaluator_failed}"
    if [[ "$reason" == receipt_carry_forward_reviewed_file_touched:* ]]; then
      refuse "$reason"
    fi
    refuse "$original_reason"
  fi
  unrelated_line="^ok unrelated approved=([0-9a-f]{40}) head=([0-9a-f]{40}) conditions=($unrelated_conditions) base=([^ ]+) base_oid=([0-9a-f]{40}) files_sha256=([0-9a-f]{64})( single_family_docs| carry_delta=(docs|tests) carried=([0-9a-f]{40}))?\$"
  if ! [[ "$reason" =~ $unrelated_line ]] || [ "${BASH_REMATCH[2]}" != "$sha" ]; then
    printf '%s\n' "unrelated_update_refused: a evaluator_failed: $reason" >&2
    log_fallback first refused "" "unrelated_update_refused: a evaluator_failed: $reason"
    refuse "$original_reason"
  fi
  approved_head="${BASH_REMATCH[1]}"
  first_conditions="${BASH_REMATCH[3]}"
  base_name="${BASH_REMATCH[4]}"
  files_sha256="${BASH_REMATCH[6]}"
  first_suffix="${BASH_REMATCH[7]}"
  first_single_family=""
  [ "$first_suffix" != " single_family_docs" ] || first_single_family="$first_suffix"
  first_carry_kind="${BASH_REMATCH[8]}"
  first_carried="${BASH_REMATCH[9]}"
else
  ok_line='^ok base=([^ ]+) base_oid=([0-9a-f]{40}) files_sha256=([0-9a-f]{64})( single_family_docs| sol_refused)?$'
  if ! [[ "$reason" =~ $ok_line ]]; then
    refuse "evaluator_failed: $reason"
  fi
  files_sha256="${BASH_REMATCH[3]}"
  base_name="${BASH_REMATCH[1]}"
  [ "${BASH_REMATCH[4]}" != " sol_refused" ] || first_sol_refused=true
fi

# The second list first, then the final state read: no metadata the merge
# rests on is older than the list.
refusal_stage="final_read"
if ! read_files > "$recheck_path"; then
  [ -z "$approved_head" ] || log_fallback recheck refused "$approved_head" "pr_files_unresolved: compare_unreadable"
  refuse "pr_files_unresolved: compare_unreadable: gh api $compare_endpoint failed"
fi
if ! final_json="$(read_state)"; then
  [ -z "$approved_head" ] || log_fallback recheck refused "$approved_head" "pr_view_failed"
  refuse "pr_view_failed"
fi
refusal_stage="recheck"
if ! reason="$(python3 -I "$here/review_receipts.py" recheck "$sha" "$receipts" "$number" --files "$recheck_path" --state1 "$state1_path" --files-sha256 "$files_sha256" --owner "$owner" --repo "$name" <<<"$final_json")"; then
  original_reason="${reason:-evaluator_failed}"
  if [ -z "$approved_head" ]; then
    refuse "$original_reason"
  elif [[ "$original_reason" == receipt_stale_head:* ]]; then
    :
  elif [[ "$original_reason" == receipt_one_family_only:*carry_candidate=1* ]]; then
    :
  else
    log_fallback recheck refused "$approved_head" "$original_reason"
    refuse "$original_reason"
  fi
  if ! reason="$(run_unrelated "$sha" "$receipts" "$number" --files "$recheck_path" --owner "$owner" --repo "$name" --approved-head "$approved_head" <<<"$final_json")"; then
    printf '%s\n' "${reason:-unrelated_update_refused: a evaluator_failed}" >&2
    log_fallback recheck refused "$approved_head" "${reason:-unrelated_update_refused: a evaluator_failed}"
    if [[ "$reason" == receipt_carry_forward_reviewed_file_touched:* ]]; then
      refuse "$reason"
    fi
    refuse "$original_reason"
  fi
  unrelated_line="^ok unrelated approved=([0-9a-f]{40}) head=([0-9a-f]{40}) conditions=($unrelated_conditions) base=([^ ]+) base_oid=([0-9a-f]{40}) files_sha256=([0-9a-f]{64})( single_family_docs| carry_delta=(docs|tests) carried=([0-9a-f]{40}))?\$"
  if ! [[ "$reason" =~ $unrelated_line ]] || [ "${BASH_REMATCH[1]}" != "$approved_head" ] || [ "${BASH_REMATCH[2]}" != "$sha" ] || [ "${BASH_REMATCH[6]}" != "$files_sha256" ]; then
    printf '%s\n' "unrelated_update_refused: a evaluator_failed: $reason" >&2
    log_fallback recheck refused "$approved_head" "unrelated_update_refused: a evaluator_failed: $reason"
    refuse "$original_reason"
  fi
fi
single_family_suffix=""
single_family_docs=false
sol_refused=false
accepted_conditions=""
# The head the final gate approved, from its own last line: empty for a
# direct `ok` (the merged head itself), else that line's approved head.
gate_approved=""
single_family_reason='^ok single_family_docs$'
if [[ "$reason" =~ $single_family_reason ]]; then
  single_family_docs=true
elif [ "$reason" = "ok sol_refused" ]; then
  sol_refused=true
elif [ "$reason" = "ok" ]; then
  :
elif [ -n "$approved_head" ] && [[ "$reason" =~ $unrelated_line ]]; then
  accepted_conditions="${BASH_REMATCH[3]}"
  gate_approved="${BASH_REMATCH[1]}"
  [ "${BASH_REMATCH[7]}" != " single_family_docs" ] || single_family_docs=true
  carry_kind="${BASH_REMATCH[8]}"
  carried="${BASH_REMATCH[9]}"
else
  refuse "evaluator_failed: $reason"
fi
if [ -n "$approved_head" ]; then
  # The recheck must name the same kind of approval, and the same (e), as
  # the first read: single_family_docs on one read only refuses, and so does
  # a delta carry of another kind or another carried head.
  first_single=false
  [ -z "$first_single_family" ] || first_single=true
  if [ "$single_family_docs" != "$first_single" ] || { [ -n "$accepted_conditions" ] && [ "$accepted_conditions" != "$first_conditions" ]; } || [ "$carry_kind" != "$first_carry_kind" ] || [ "$carried" != "$first_carried" ]; then
    disagreement="unrelated_update_refused: a evaluator_failed: the recheck disagrees with the first read (conditions=$first_conditions$first_suffix): $reason"
    printf '%s\n' "$disagreement" >&2
    log_fallback recheck refused "$approved_head" "$disagreement"
    refuse "$disagreement"
  fi
  [ -n "$accepted_conditions" ] || accepted_conditions="$first_conditions"
fi
# The Sol refusal pair merges on the direct path only, and both reads must
# approve on it: never through the unrelated-update fallback, never as a
# train member.
if [ "$sol_refused" = true ] || [ "$first_sol_refused" = true ]; then
  if [ -n "$approved_head" ]; then
    refuse "sol_refused_unrelated_refused: a head approved on the Sol refusal pair merges on the direct path only, never through the unrelated-update fallback"
  fi
  if [ -n "$train_manifest" ]; then
    refuse "sol_refused_train_refused: a head approved on the Sol refusal pair merges on the direct path only, never as a train member"
  fi
  if [ "$sol_refused" != "$first_sol_refused" ]; then
    refuse "sol_refused_reads_disagree: read 1 and the recheck must both approve on the Sol refusal pair: $reason"
  fi
fi
sol_refused_suffix=""
[ "$sol_refused" = false ] || sol_refused_suffix=" sol_refused"
[ "$single_family_docs" = false ] || single_family_suffix=" single_family_docs"
carry_suffix=""
[ -z "$carry_kind" ] || carry_suffix=" carry_delta=$carry_kind carried=$carried"
if [ -n "$approved_head" ]; then
  log_fallback recheck accepted "$approved_head" "$reason"
  echo "unrelated_update_accepted: approved=$approved_head head=$sha conditions=$accepted_conditions$single_family_suffix$carry_suffix"
fi

# Every route passes this final-approval check, including unrelated and train.
if [ -n "$items" ]; then
  refusal_stage="decisions_guard"
  if ! out="$(python3 -I -c "$DECISIONS_GUARD_PY" "$here/row-item.sh" "$items" "${gate_approved:-$sha}" "$carried" "${LEDGER_HARNESS:-merge-pr}" </dev/null)"; then
    refuse "${out:-merge_pr_decisions_guard_failed: evaluator_failed}"
  fi
  [ "$out" = "ok" ] || refuse "merge_pr_decisions_guard_failed: $out"
fi

# The direct path (the final gate's plain ok, ok single_family_docs or ok
# sol_refused, without --train): the pinned head needs a green post-READY
# pull_request run of its
# own (merge_pr_runs.py). The identity is read again first, and compared there
# with the one read 1 pinned. The unrelated fallback proves (e) itself, and a
# train member proves L5 and L6.
if [ -z "$train_manifest" ] && [ -z "$gate_approved" ]; then
  refusal_stage="ci"
  if ! identity_again="$(gh api graphql -f query="$PR_IDENTITY_QUERY" -f owner="$owner" -f name="$name" -F number="$number")"; then
    refuse "unchecked_head: the identity re-read failed"
  fi
  if ! reason="$(python3 -I "$here/merge_pr_runs.py" "$owner" "$name" "$number" "$sha" --files "$recheck_path" --pinned "$identity_json" --identity "$identity_again" <<<"$final_json")"; then
    refuse "unchecked_head: ${reason:-run check failed}"
  fi
  [ "$reason" = "ok" ] || refuse "unchecked_head: run check failed: $reason"
fi

# The train certificate (L1-L7), on the final state read, before the base check.
train_suffix=""
if [ -n "$train_manifest" ]; then
  refusal_stage="train"
  if ! train_line="$(python3 -I "$here/review_receipts.py" train "$sha" "$receipts" "$number" --manifest "$train_manifest" --owner "$owner" --repo "$name" --approved "${gate_approved:-$sha}" ${single_family_suffix:+--single-family-docs} <<<"$final_json")"; then
    refuse "${train_line:-evaluator_failed}"
  fi
  train_ok='^ok train train_pr=([1-9][0-9]*) member=([1-9][0-9]*)/([1-9][0-9]*) reviewed=([0-9a-f]{40}) head=([0-9a-f]{40}) tree=([0-9a-f]{40})$'
  if ! [[ "$train_line" =~ $train_ok ]] || [ "${BASH_REMATCH[5]}" != "$sha" ]; then
    refuse "evaluator_failed: $train_line"
  fi
  train_suffix=" train=#${BASH_REMATCH[1]} ${BASH_REMATCH[2]}/${BASH_REMATCH[3]}"
fi

# Last read before the merge: the base branch's tip must be in the head.
refusal_stage="base_in_head"
if ! reason="$(python3 -I "$here/base_in_head.py" "$owner" "$name" "$sha" "$base_name")"; then
  refuse "${reason:-evaluator_failed}"
fi
[ "$reason" = "ok" ] || refuse "evaluator_failed: $reason"

# The intent log entry goes in before GitHub is asked to merge, and stays.
refusal_stage="intent_log"
if [ "$single_family_docs" = true ]; then
  if ! printf 'merge-pr: single_family_docs %s head=%s\n' "$url" "$sha" >> "$single_family_log"; then
    refuse "single_family_log_unwritable: $single_family_log"
  fi
fi
# A Sol refusal pair merge is logged the same way.
if [ "$sol_refused" = true ]; then
  if ! printf 'merge-pr: sol_refused %s head=%s\n' "$url" "$sha" >> "$sol_refused_log"; then
    refuse "sol_refused_log_unwritable: $sol_refused_log"
  fi
fi
# A delta carry is logged the same way, with the head it approved and the
# GPT-family head it carried.
if [ -n "$carry_kind" ]; then
  if ! printf 'merge-pr: carry_delta=%s %s head=%s approved=%s carried=%s\n' "$carry_kind" "$url" "$sha" "$gate_approved" "$carried" >> "$carry_delta_log"; then
    refuse "carry_delta_log_unwritable: $carry_delta_log"
  fi
fi

# The reviewed-head record: the final gate's approval, fsynced under a fresh
# attempt id before the merge call that carries that id.
refusal_stage="reviewed_head_log"
if [ -n "$train_manifest" ]; then
  record_path="train"
elif [ -n "$gate_approved" ]; then
  record_path="unrelated"
else
  record_path="direct"
fi
if ! record_line="$(python3 -I "$here/review_receipts.py" reviewed-head-record "$receipts" --repo "$owner/$name" --pr "$number" --head "$sha" --approved "${gate_approved:-$sha}" --path "$record_path")"; then
  refuse "${record_line:-reviewed_head_log_unwritable: evaluator_failed}"
fi
attempt_ok='^ok attempt=([0-9a-f]{32})$'
if ! [[ "$record_line" =~ $attempt_ok ]]; then
  refuse "evaluator_failed: $record_line"
fi
attempt="${BASH_REMATCH[1]}"

# The train is `landing` from its first member's merge call on.
if [ -n "$train_manifest" ]; then
  refusal_stage="train_record"
  if ! reason="$(python3 -I "$here/review_receipts.py" train-landing "$sha" "$receipts" "$number" --manifest "$train_manifest")"; then
    refuse "${reason:-evaluator_failed}"
  fi
  [ "$reason" = "ok" ] || refuse "evaluator_failed: $reason"
fi

[ -z "$train_manifest" ] || train_pending="train_landed_interrupted"
merge_rc=0
merge_out="$(gh pr merge "$url" --squash --match-head-commit "$sha" --body "Merge-Attempt: $attempt" 2>&1)" || merge_rc=$?
unconfirmed_rc=0
unconfirmed_stage=""
if [ "$merge_rc" -ne 0 ]; then
  printf '%s\n' "$merge_out" >&2
  unconfirmed_rc="$merge_rc"
  unconfirmed_stage="train_merge_call_failed"
elif ! state_json="$(gh pr view "$url" --json state)"; then
  echo "merge-pr: merge ran but MERGED could not be confirmed: $url" >&2
  unconfirmed_rc=4
  unconfirmed_stage="train_merge_unconfirmed"
elif ! printf '%s' "$state_json" | grep -Eq '"state"[[:space:]]*:[[:space:]]*"MERGED"'; then
  echo "merge-pr: merge ran but PR is not MERGED: $url" >&2
  unconfirmed_rc=4
  unconfirmed_stage="train_merge_not_merged"
fi
landed_ok='^ok landed=[0-9a-f]{40} tree=[0-9a-f]{40}$'
# With --train, MERGED unconfirmed reconciles through L8 or halts the train.
if [ "$unconfirmed_rc" -ne 0 ]; then
  [ -n "$train_manifest" ] || exit "$unconfirmed_rc"
  train_pending=""
  landed_rc=0
  landed_line="$(train_unconfirmed "$unconfirmed_stage")" || landed_rc=$?
  if [ "$landed_rc" -ne 0 ] || ! [[ "$landed_line" =~ $landed_ok ]]; then
    echo "merge-pr: the train halted: ${landed_line:-$unconfirmed_stage: evaluator_failed}" >&2
    exit "$unconfirmed_rc"
  fi
  ( trap '' PIPE; echo "merge-pr: $url reads MERGED at the member's predicted tree; the landing is recorded" >&2 ) || true
fi
log_refusal merged
# L8: the landed tree, confirmed and recorded, or the train halts (exit 5).
if [ -n "$train_pending" ]; then
  landed_rc=0
  landed_line="$(python3 -I "$here/review_receipts.py" train-landed "$sha" "$receipts" "$number" --manifest "$train_manifest" --owner "$owner" --repo "$name")" || landed_rc=$?
  train_pending=""
  if [ "$landed_rc" -ne 0 ] || ! [[ "$landed_line" =~ $landed_ok ]]; then
    ( trap '' PIPE; echo "merge-pr: merged $url head=$sha, then the train halted: ${landed_line:-train_landed_unrecorded: evaluator_failed}" >&2 ) || true
    # The pull request did merge: its items close, and the exit stays 5.
    record_items || true
    exit 5
  fi
fi
echo "merge-pr: merged $url head=$sha squash$single_family_suffix$sol_refused_suffix$train_suffix"
# Last: the --items ledger write (or the omission finding); the run exits 0.
record_items || true
"""


@pytest.fixture(scope="module")
def decisions_base():
    source = DECISIONS_BASE_SOURCE
    guard = source.split("DECISIONS_GUARD_PY='", 1)[1].split("'\n", 1)[0]
    return source, guard


def test_decisions_base_source_is_the_base_commit_blob():
    """The embedded text is the exact file at DECISIONS_BASE, byte for byte.

    A shallow checkout has no such commit, so the text is carried here; its git
    blob id (computed with no repository) must match the one recorded when it was
    extracted from that commit, so an edit to a single byte turns this red.
    """
    data = DECISIONS_BASE_SOURCE.encode("utf-8")
    assert hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == DECISIONS_BASE_BLOB


@pytest.fixture
def decisions_module():
    spec = importlib.util.spec_from_file_location("merge_pr_decisions", DECISIONS_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("value,expected", [
    (None, 120), ("5", 5), ("0042", 42), ("600", 600),
], ids=["default", "minimum", "override", "maximum"])
def test_decisions_read_timeout_per_call(decisions_module, monkeypatch, capsys, value, expected):
    key = "MERGE_PR_DECISIONS_READ_TIMEOUT"
    if value is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, value)
    bounds = []

    class Process:
        returncode = 0

        def communicate(self, timeout=None):
            bounds.append(timeout)
            monkeypatch.setenv(key, "invalid")
            return b"DECISIONS: reviewed\n", b""

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: Process())
    code = decisions_module.main(["row-item.sh", "A,B", SHA, OTHER, "merge-pr"])
    assert bounds == [expected] * 4
    assert (code, capsys.readouterr().out) == (0, "ok\n")


def test_decisions_read_timeout_cleanup(decisions_module, monkeypatch, capsys):
    events = []

    class Process:
        pid = 123

        def communicate(self, timeout=None):
            if timeout is not None:
                events.append(("wait", timeout))
                raise subprocess.TimeoutExpired("reader", timeout)
            events.append("drain")
            return b"DECISIONS: too late\n", b""

    def spawn(argv, **kwargs):
        events.append(("session", kwargs["start_new_session"]))
        return Process()

    monkeypatch.setenv("MERGE_PR_DECISIONS_READ_TIMEOUT", "5")
    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(os, "killpg", lambda pid, sig: events.append((pid, sig)))
    code = decisions_module.main(["row-item.sh", "A,B", SHA, "", "merge-pr"])
    assert (code, capsys.readouterr().out) == (2, "merge_pr_decisions_guard_failed A: TimeoutExpired\n")
    assert events == [("session", True), ("wait", 5), (123, signal.SIGKILL), "drain"]


def decisions_parity(monkeypatch, decisions_base, module, popen, items=("A",),
                     approved="a" * 40):
    """Compare the complete CLI result and ordered child reads against the base."""
    argv = ["row-item.sh", ",".join(items), approved, "", "parity-harness"]
    observed = []
    for candidate in (False, True):
        calls = []

        def recording(args, **kwargs):
            calls.append((args, kwargs))
            return popen(args, **kwargs)

        output = io.StringIO()
        with monkeypatch.context() as patch, contextlib.redirect_stdout(output):
            # Compare at the immutable base's own bound, including its embedded reader.
            patch.setenv("MERGE_PR_DECISIONS_READ_TIMEOUT", "30")
            patch.setattr(subprocess, "Popen", recording)
            patch.setattr(sys, "argv", ["guard", *argv])
            try:
                if candidate:
                    code = module.main(argv)
                else:
                    exec(decisions_base[1], {"__name__": "base_decisions_guard"})
                    code = 0
            except SystemExit as exc:
                code = exc.code
        observed.append((code, output.getvalue(), calls))
    assert observed[1] == observed[0], observed
    return observed[1]


def decisions_answer(status=0, out=b"DECISIONS: x\n", err=b""):
    class Process:
        returncode = status

        def communicate(self, timeout=None):
            assert timeout == 30
            return out, err

    return Process()


@pytest.mark.parametrize("out,err", [
    (b"DECISIONS: x", b""),
    (b"DECISIONS: x\n", b""),
    (b"DECISIONS: x\r\n", b""),
    (b"DECISIONS: x\n", b"warning\n"),
    (b"DECISIONS: \xff\n", b""),
    (b"DECISIONS:  \n", b""),
], ids=["no-terminator", "lf", "crlf", "warning", "replacement", "space-suffix"])
def test_decisions_extraction_envelope_accepts(monkeypatch, decisions_base, decisions_module, out, err):
    code, line, calls = decisions_parity(
        monkeypatch, decisions_base, decisions_module,
        lambda *args, **kwargs: decisions_answer(out=out, err=err),
    )
    assert (code, line) == (0, "ok\n")
    assert calls == [(
        ["bash", "row-item.sh", "decisions-show", "A", "--head", "a" * 40,
         "--harness", "parity-harness", "--agent", "merge-pr"],
        dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
             start_new_session=True),
    )]


@pytest.mark.parametrize("status,out,err,token,detail", [
    (1, b"", b"missing proposal\n", "unreviewed", "missing proposal"),
    (1, b"DECISIONS: plausible\n", b"", "unreviewed", "off-grammar proposal answer"),
    (2, b"DECISIONS: plausible\n", b"unreadable\n", "guard_failed", "unreadable"),
    (3, b"", b"malformed\n", "guard_failed", "malformed"),
    (-9, b"", b"", "guard_failed", "off-grammar proposal answer"),
    (2, b"", b"x" * 310 + b"\nsecond", "guard_failed", "x" * 300),
    (0, b"", b"", "guard_failed", "off-grammar proposal answer"),
    (0, b"x\n", b"", "guard_failed", "off-grammar proposal answer"),
    (0, b"decisions: x\n", b"", "guard_failed", "off-grammar proposal answer"),
    (0, b"DECISIONS: \n", b"", "guard_failed", "off-grammar proposal answer"),
    (0, b"DECISIONS: x\nDECISIONS: y\n", b"", "guard_failed", "off-grammar proposal answer"),
    (0, b"DECISIONS: x\n\n", b"", "guard_failed", "off-grammar proposal answer"),
    (0, b"- DECISIONS: x\n", b"", "guard_failed", "off-grammar proposal answer"),
    (0, b"```\nDECISIONS: x\n```\n", b"", "guard_failed", "off-grammar proposal answer"),
    (0, "DECISIONS: x\u2028y".encode(), b"", "guard_failed", "off-grammar proposal answer"),
], ids=["missing-proposal", "status-one-plausible", "status-two", "status-three", "signal",
        "detail-cap", "empty", "prefix-missing", "prefix-case", "empty-suffix", "two-lines",
        "blank-line", "bullet", "fence", "unicode-line"])
def test_decisions_extraction_envelope_refuses(
        monkeypatch, decisions_base, decisions_module, status, out, err, token, detail):
    code, line, calls = decisions_parity(
        monkeypatch, decisions_base, decisions_module,
        lambda *args, **kwargs: decisions_answer(status, out, err), items=("A", "B"),
    )
    head = " head=" + "a" * 40 if token == "unreviewed" else ""
    assert (code, line) == (2, f"merge_pr_decisions_{token} A{head}: {detail}\n")
    assert [args[3] for args, _ in calls] == ["A"]


@pytest.mark.parametrize("failure", ["spawn", "timeout", "communicate"])
def test_decisions_extraction_process_failure(monkeypatch, decisions_base, decisions_module, failure):
    killed = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    error = {"spawn": OSError(), "timeout": subprocess.TimeoutExpired("reader", 30),
             "communicate": RuntimeError()}[failure]

    class Process:
        pid = 123
        returncode = 2

        def communicate(self, timeout=None):
            if timeout is not None:
                assert timeout == 30
                raise error
            return b"", b""

    def popen(*args, **kwargs):
        if failure == "spawn":
            raise error
        return Process()

    code, line, calls = decisions_parity(monkeypatch, decisions_base, decisions_module, popen)
    assert (code, line) == (2, f"merge_pr_decisions_guard_failed A: {type(error).__name__}\n")
    assert len(calls) == 1
    assert killed == ([] if failure == "spawn" else [(123, signal.SIGKILL)] * 2)


@pytest.mark.parametrize("failure", [
    SystemExit(0), SystemExit(2), RuntimeError(), subprocess.TimeoutExpired("reader", 30),
    KeyboardInterrupt(), "nonzero",
], ids=["exit-zero", "exit-two", "runtime", "timeout", "base-exception", "nonzero"])
def test_decisions_extraction_runner_is_total(decisions_module, failure):
    calls = []

    def runner(argv):
        calls.append(argv)
        if failure == "nonzero":
            return subprocess.CompletedProcess(argv, 2, b"DECISIONS: plausible\n", b"reader failed\n")
        raise failure

    try:
        result = decisions_module.check_decisions("row-item.sh", ["A", "B"], "a" * 40, "", "test", runner)
    except BaseException as exc:
        raise AssertionError(f"check_decisions raised {type(exc).__name__}: {exc}") from exc
    assert result.status == "guard_failed", result
    assert (result.item, result.head, result.detail) == (
        "A", "a" * 40, "reader failed" if failure == "nonzero" else type(failure).__name__,
    )
    assert len(calls) == 1


@pytest.mark.parametrize("items", [[], [""], ["A", ""], ["", "A"]], ids=[
    "empty-list", "empty-element", "trailing-empty", "leading-empty",
])
def test_decisions_extraction_empty_is_not_ok(decisions_module, items):
    calls = []

    def runner(argv):
        calls.append(argv[3])
        return subprocess.CompletedProcess(argv, 0, b"DECISIONS: x\n", b"")

    result = decisions_module.check_decisions("row-item.sh", items, "a" * 40, "", "test", runner)
    assert result.status == "guard_failed", result
    assert result.item == ""
    assert result.detail
    assert calls == (["A"] if items == ["A", ""] else [])


@pytest.mark.parametrize("case", [
    "record", "attested-leap", "multiple-records", "separator-text", "tab-dash",
    "nbsp-dash", "multibyte-cap", "session-record", "orchestrator-empty", "legacy",
    "ordered-items", "unrelated-approved", "missing-proposal", "missing-item",
    "second-missing", "unreadable", "malformed-payload", "bad-case", "leading-space",
    "trailing-space", "bad-pointer", "missing-pointer", "invalid-date", "over-cap",
    "line-break", "receipt-only", "waiver-only", "merge-head-only", "other-head-only",
])
def test_decisions_extraction_ledger_parity(
        tmp_path, monkeypatch, decisions_base, decisions_module, case):
    import test_row_item as row

    db = tmp_path / "ledger.db"
    value = row.DECISION_VALUE
    accepted = {
        "record", "attested-leap", "multiple-records", "separator-text", "tab-dash",
        "nbsp-dash", "multibyte-cap", "session-record", "orchestrator-empty", "legacy",
        "ordered-items", "unrelated-approved",
    }
    values = {
        "attested-leap": row.ATTESTED_2000.replace("2000-01-01", "2000-02-29"),
        "multiple-records": "D1: indexed — reversible · D2: checked — bounded — acme/repo#7",
        "separator-text": "D1: x · free text — reversible — acme/repo#7",
        "tab-dash": "D1: indexed\t—\treversible — acme/repo#7",
        "nbsp-dash": "D1: indexed\u00a0—\u00a0reversible — acme/repo#7",
        "multibyte-cap": row.decision_of_bytes(100000, "é"),
        "session-record": row.SESSION_VALUE,
        "orchestrator-empty": row.ORCH_2000,
        "bad-case": value.replace("D1:", "d1:"),
        "leading-space": " " + value,
        "trailing-space": value + " ",
        "bad-pointer": value.replace("acme/repo#7", "acme/repo#0"),
        "missing-pointer": "D1: indexed — reversible",
        "invalid-date": row.ATTESTED_2000.replace("2000-01-01", "2001-02-29"),
        "over-cap": row.decision_of_bytes(100001),
        "line-break": value + "\nD2: next",
    }
    value = values.get(case, value)
    stored_item = "rm-A" if case == "legacy" else "A"
    items = ("A", "B") if case in ("ordered-items", "second-missing") else ("A",)
    if case != "missing-item":
        row.mint(tmp_path, db, stored_item)
    if len(items) == 2:
        row.mint(tmp_path, db, "B")
    _loop, store = row.lib()

    def seed(item, text, key):
        with store.open_ledger(db) as lg:
            lg.append(kind="item.note", payload={"text": text}, item_id=item,
                      harness="fixture", idempotency_key=key)

    absent = {"missing-proposal", "missing-item", "receipt-only", "waiver-only",
              "merge-head-only", "other-head-only", "unreadable"}
    if case not in absent:
        seed(stored_item, "garbage" if case == "malformed-payload" else "DECISIONS: " + value,
             f"row-item:decisions-proposed:{stored_item}:{'a' * 40}")
    if case == "ordered-items":
        seed("B", "DECISIONS: " + row.DECISION_OTHER,
             f"row-item:decisions-proposed:B:{'a' * 40}")
    if case in ("merge-head-only", "other-head-only"):
        head = "b" * 40 if case == "merge-head-only" else "c" * 40
        seed("A", "DECISIONS: " + row.DECISION_OTHER, f"row-item:decisions-proposed:A:{head}")
    if case == "receipt-only":
        seed("A", "DECISIONS: " + value, "row-item:decisions:A")
    if case == "waiver-only":
        seed("A", "hand merge", "row-item:note:A:decisions-waiver")
    if case == "unreadable":
        db.write_bytes(b"not sqlite")
    env = row.base_env(tmp_path, db)
    real_popen = subprocess.Popen

    def popen(argv, **kwargs):
        return real_popen(["bash", str(row.HELPER), *argv[2:]], env=env, **kwargs)

    code, line, calls = decisions_parity(
        monkeypatch, decisions_base, decisions_module, popen, items=items,
    )
    if case in accepted:
        assert (code, line) == (0, "ok\n")
    else:
        unreviewed = case in absent - {"unreadable"} or case == "second-missing"
        token = "unreviewed" if unreviewed else "guard_failed"
        item = "B" if case == "second-missing" else "A"
        assert code == 2
        assert line.startswith(f"merge_pr_decisions_{token} {item}"), line
    expected = list(items) if case in accepted or case == "second-missing" else ["A"]
    assert [args[3] for args, _ in calls] == expected
    assert [args[5] for args, _ in calls] == ["a" * 40] * len(expected)


# Fixed-head goldens captured from review_receipts.py at 866e6b12. These call
# the native consumers, not an alternate implementation of their policy.
FACTS_A, FACTS_M, FACTS_S, FACTS_OFF = (letter * 40 for letter in "abcd")
FACTS_CHAIN = {FACTS_A: 0, FACTS_M: 1, FACTS_S: 2}
FACTS_HARDEN_REFUSAL = (
    "harden_without_hardening_line: harden a.sh:3 — finding at a.sh:3"
    " [raised claude-empirical r1] (a hardening line reads: "
    "Hardening: <repo-relative-path>:<line> — <ticket>[ (alias <ALIAS>)]; "
    "a carried finding needs none once a settle command of its lane names it fixed; "
    "a blind round confirms no fix)"
)


def facts_entry(path, head=FACTS_A, round_number=1, lane="claude-empirical", cells=(), **fields):
    model = SONNET if lane == "claude-empirical" else SOL
    doc = rubric(
        (lane, model), [finding("a.sh", 3, cell) for cell in cells],
        head=head, round=round_number, round_order="enforced", **fields,
    )
    return {
        "path": path, "doc": doc, "lane": lane,
        "family": "claude" if lane == "claude-empirical" else "gpt",
        "lane_present": True, "directory_round": round_number, "settled": False,
    }


def facts_inputs(case):
    """Real receipt documents; only the exact-object transport is injected."""
    bug = facts_entry("z-bug", cells=("block",))
    harden = facts_entry("harden", head=FACTS_M, cells=("harden",))
    unknown = facts_entry("unknown", head=FACTS_S, round_number=None, lane="codex")
    earlier = facts_entry("earlier", head=FACTS_M, round_number=3, lane="sol")
    later = facts_entry("later", head=FACTS_S, round_number=2, lane="sol")
    duplicate = facts_entry("duplicate", head=FACTS_S, round_number=2, lane="sol")
    body = ""
    prefix = "unrelated_update_refused: a "
    if case == "X01":
        missing = facts_entry("missing", head="f" * 40, lane="sol")
        entries = [bug, missing]
        expected = prefix + f"receipt_head_unresolved: missing reviewed_head={'f' * 40}"
    elif case in ("X02", "X12"):
        entries = [bug, facts_entry("bad-rubric", lane="sol", severity_rubric="future")]
        if case == "X12":
            entries.reverse()
            entries.append(facts_entry("unknown", round_number=None, lane="sol"))
        expected = prefix + "receipt_rubric_unknown: bad-rubric severity_rubric='future'"
    elif case == "X05":
        entries, expected = [harden, unknown], FACTS_HARDEN_REFUSAL
    elif case == "X06":
        entries = [earlier, later, duplicate, unknown]
        expected = prefix + "receipt_round_unknown: unknown"
    elif case == "X07":
        entries = [earlier, later, duplicate]
        expected = prefix + "receipt_round_duplicate: lane=sol round=2 paths=duplicate,later"
    elif case == "X08":
        entries = [earlier, later]
        expected = prefix + "receipt_round_nonmonotonic: lane=sol earlier=earlier:3 later=later:2"
    elif case == "X09":
        entries = [
            facts_entry("old-bug", head=FACTS_M, cells=("block",)),
            facts_entry("successor", head=FACTS_S, round_number=2),
        ]
        expected = None
    elif case in ("X13", "X14"):
        entries = [bug, facts_entry("a-bug", cells=("block",)), harden, unknown]
        if case == "X14":
            body = WAIVER_BODY
        expected = FACTS_HARDEN_REFUSAL if body else prefix + "open_bug_without_waiver: a-bug"
    elif case == "X15":
        entries = [bug, facts_entry("harden", cells=("harden",), lane="sol")]
        expected = prefix + "open_bug_without_waiver: z-bug"
    elif case == "X16":
        entries = [
            facts_entry("bad-round-and-rubric", round_number=None, severity_rubric="future"),
            facts_entry("sol", lane="sol"),
        ]
        expected = prefix + "receipt_round_unknown: bad-round-and-rubric"
    else:
        raise AssertionError(case)
    peers = [(entry["lane"], entry["doc"]) for entry in entries]
    for entry in entries:
        entry["peers"] = peers
    groups = {}
    for entry in entries:
        if entry["doc"]["reviewed_head"] == FACTS_A and type(entry["doc"]["round"]) is int:
            groups.setdefault(entry["lane"], []).append(entry)
    return entries, groups, body, expected


def facts_transport(monkeypatch, reader):
    def fetch(git_dir, repository, oid, label):
        if oid == "f" * 40:
            raise reader.Refusal("exact object unavailable")
        return oid

    monkeypatch.setattr(reader, "_fetch_exact", fetch)
    monkeypatch.setattr(reader, "_tree_oid", lambda git_dir, ref: "e" * 40)


def facts_gate(reader, entries, groups, body):
    return reader._receipt_round_and_tree_gate(
        {"body": body}, entries, FACTS_A, groups, FACTS_CHAIN, {"e" * 40},
        ["notes.md"], digest(["notes.md"]), git_dir="unused", repository="unused",
    )


@pytest.mark.parametrize("case", [
    "X01", "X02", "X05", "X06", "X07", "X08", "X09", "X13", "X14",
    "X12", "X15", "X16",
])
def test_receipt_facts_native_goldens(reader, monkeypatch, case):
    entries, groups, body, expected = facts_inputs(case)
    facts_transport(monkeypatch, reader)
    observed = None
    try:
        if case in ("X12", "X15", "X16"):
            reader.unrelated_approved_head(
                {"body": body}, entries, [FACTS_A], ["notes.md"], digest(["notes.md"])
            )
        else:
            facts_gate(reader, entries, groups, body)
    except reader.Refusal as refusal:
        observed = str(refusal)
    assert observed == expected, f"{case}: expected {expected!r}, observed {observed!r}"


def test_receipt_facts_named_head_X10(reader, monkeypatch):
    old = facts_entry("old", cells=("block",))
    current = facts_entry("current", round_number=2)
    nearer = [
        facts_entry("near-claude", head=FACTS_S, round_number=3),
        facts_entry("near-sol", head=FACTS_S, lane="sol"),
    ]
    entries = [old, *nearer, current]
    groups = reader._receipt_round_groups(entries, FACTS_A)
    assert groups == {"claude-empirical": [old, current]}
    assert groups["claude-empirical"][0] is old
    facts_transport(monkeypatch, reader)
    facts = reader._receipt_guard_facts(
        entries, FACTS_A, groups, FACTS_CHAIN, {"e" * 40},
        ["notes.md"], digest(["notes.md"]), git_dir="unused", repository="unused",
    )
    assert facts.open_entries == [old]
    assert facts.open_entries[0] is old


@pytest.mark.parametrize("other_head", [False, True], ids=["named", "other"])
def test_receipt_facts_round_group_X11(reader, other_head):
    good = facts_entry("good")
    bad = facts_entry("bad", head=FACTS_OFF if other_head else FACTS_A, round_number=None)
    if not other_head:
        with pytest.raises(reader.Refusal) as caught:
            reader._receipt_round_groups([good, bad], FACTS_A)
        assert str(caught.value) == "unrelated_update_refused: a receipt_round_unknown: bad"
    else:
        assert reader._receipt_round_groups([good, bad], FACTS_A) == {"claude-empirical": [good]}


@pytest.mark.parametrize("equal_tree", [True, False], ids=["equal-tree", "different-tree"])
def test_receipt_facts_complete_record(reader, monkeypatch, equal_tree):
    """Every returned field, active off-chain BUGs and entry identity are evidence."""
    old = facts_entry("superseded", head=FACTS_OFF, cells=("block",))
    approved = facts_entry("approved", round_number=2)
    bug = facts_entry("bug", head=FACTS_M, round_number=3, cells=("block",))
    off_bug = facts_entry("off-bug", head="9" * 40, round_number=4, cells=("block",))
    unknown = facts_entry("unknown", head=FACTS_S, round_number=None, lane="codex")
    earlier = facts_entry("earlier", head=FACTS_M, round_number=3, lane="sol")
    later = facts_entry("later", head=FACTS_S, round_number=2, lane="sol")
    duplicate = facts_entry("duplicate", head=FACTS_S, round_number=2, lane="sol")
    entries = [old, approved, bug, off_bug, unknown, earlier, later, duplicate]
    facts_transport(monkeypatch, reader)
    off_tree = ("e" if equal_tree else "8") * 40
    monkeypatch.setattr(reader, "_tree_oid", lambda git_dir, ref: off_tree)
    facts = reader._receipt_guard_facts(
        entries, FACTS_A, {"claude-empirical": [approved]}, FACTS_CHAIN, {"e" * 40},
        ["notes.md"], digest(["notes.md"]), git_dir="unused", repository="unused",
    )
    assert facts.open_entries == [bug, off_bug]
    assert all(actual is original for actual, original in zip(facts.open_entries, [bug, off_bug]))
    assert facts.counted == [
        (entry["path"], entry["family"], entry["doc"]["open_bugs"], [])
        for entry in entries if entry is not old and (entry is not off_bug or equal_tree)
    ]
    assert facts.unknown == [unknown]
    assert facts.duplicates == [("sol", 2, [duplicate, later])]
    assert facts.nonmonotonic == [(earlier, duplicate), (earlier, later)]
    assert facts.superseded == {"superseded"}
    assert facts.tree_by_head == {"9" * 40: off_tree}


@pytest.mark.parametrize("honour_waiver", [False, True])
@pytest.mark.parametrize("body_waiver", [False, True])
def test_parent_receipt_waiver_knob(reader, monkeypatch, honour_waiver, body_waiver):
    """X03/X04: only native callers may honour a body waiver."""
    entries, groups, _, _ = facts_inputs("X14")
    facts_transport(monkeypatch, reader)
    body = WAIVER_BODY if body_waiver else ""
    with pytest.raises(reader.Refusal) as caught:
        reader._receipt_round_and_tree_gate(
            {"body": body}, entries, FACTS_A, groups, FACTS_CHAIN, {"e" * 40},
            ["notes.md"], digest(["notes.md"]), git_dir="unused", repository="unused",
            honour_waiver=honour_waiver,
        )
    expected = (FACTS_HARDEN_REFUSAL if honour_waiver and body_waiver else
                "unrelated_update_refused: a open_bug_without_waiver: a-bug")
    assert str(caught.value) == expected


@pytest.mark.parametrize("honour_waiver", [False, True])
@pytest.mark.parametrize("body_waiver", [False, True])
def test_parent_approved_head_waiver_knob(reader, honour_waiver, body_waiver):
    entries = [facts_entry("bug", cells=("block",)), facts_entry("sol", lane="sol")]
    peers = [(entry["lane"], entry["doc"]) for entry in entries]
    for entry in entries:
        entry["peers"] = peers
    observed = None
    try:
        approved, groups = reader.unrelated_approved_head(
            {"body": WAIVER_BODY if body_waiver else ""}, entries, [FACTS_A],
            ["notes.md"], digest(["notes.md"]), honour_waiver=honour_waiver,
        )
    except reader.Refusal as refusal:
        observed = str(refusal)
    expected = (None if honour_waiver and body_waiver else
                "unrelated_update_refused: a open_bug_without_waiver: bug")
    assert observed == expected
    if expected is None:
        assert approved == FACTS_A
        assert groups == {entry["lane"]: [entry] for entry in entries}


def test_retired_close_document_guard_entries_are_gone():
    retired = {
        'skills/session-handoff/close-evidence.json',
        'skills/session-handoff/close_paths_meter_contract.py',
        'skills/session-handoff/close-paths-meter.json',
        # Build the retired name so the lanes-reference scan does not mistake
        # this absence assertion for a dependency on the removed document.
        '/'.join(('scripts', 'lanes', 'close-paths-meter.json')),
    }
    inventory = json.loads((ROOT / 'guard-paths.json').read_bytes())
    assert not retired.intersection(inventory['patterns']), 'removed document paths must not remain in the guard inventory'
    assert not any(pattern in retired or path in retired for pattern, path in GUARD_EXAMPLES), 'removed paths must not remain as examples'


def decisions_v2_seed_evidence(rig, seed, *, head=SHA, carried=None):
    import base64
    path = rig.dir / receipt_rig.DECISIONS_LOG
    if seed == "accepting":
        row = dict(v=2, kind="observe", id="a" * 32, time="2026-10-25T10:03:00Z",
                   url=URL, head=head, items=["A"], approved=head, carried=carried,
                   reads=[dict(item="A", head=sha, rc=0,
                               stdout_b64=base64.b64encode(b"DECISIONS: reviewed\n").decode("ascii"))
                          for sha in ([head, carried] if carried else [head])])
        seeded = (json.dumps(row) + "\n").encode("utf-8")
    else:
        seeded = b"\x00\xffarbitrary non-empty bytes\n"
    path.write_bytes(seeded)
    return path, seeded


@pytest.mark.parametrize("seed", ["accepting", "arbitrary"])
@pytest.mark.parametrize("status,raw,reason", [
    (1, "", f"merge_pr_decisions_unreviewed A head={SHA}: off-grammar proposal answer"),
    (2, "", "merge_pr_decisions_guard_failed A: off-grammar proposal answer"),
])
def test_decisions_v2_refusal_has_no_evidence(rig, status, raw, reason, seed):
    rig.both()
    row_item_stub(rig, proposal=f"printf %s {shlex.quote(raw)}\nexit {status}")
    path, seeded = decisions_v2_seed_evidence(rig, seed)
    result = decisions_check(rig, "A")
    assert (result.returncode, result.stdout, result.stderr) == (2, reason + "\n", "")
    assert row_item_calls(rig, reads=True) == [
        ["decisions-show", "A", "--head", SHA, "--harness", "merge-pr", "--agent", "merge-pr"]]
    assert not rig.merges()
    assert path.read_bytes() == seeded


@pytest.mark.parametrize("seed", ["accepting", "arbitrary"])
def test_decisions_v2_carry_refusal_has_no_evidence(rig, seed):
    repo, carried, _, _, head = delta_carry_history(rig, [DOCS_FIX])
    delta_receipts(rig, repo, carried, head)
    rig.items = "A"
    row_item_stub(rig, proposal=f'if [ "$4" = {carried} ]; then echo "DECISIONS: other"; '
                  'else echo "DECISIONS: reviewed"; fi')
    path, seeded = decisions_v2_seed_evidence(rig, seed, head=head, carried=carried)
    result = decisions_check(rig, "A", approved=head, carried=carried)
    assert result.returncode == 2
    assert result.stdout == (
        f"merge_pr_decisions_carry_mismatch A approved={head} carried={carried}\n")
    assert result.stderr == ""
    assert not rig.merges() and not row_item_calls(rig)
    assert row_item_calls(rig, reads=True) == [
        ["decisions-show", "A", "--head", sha, "--harness", "merge-pr", "--agent", "merge-pr"]
        for sha in (head, carried)]
    assert path.read_bytes() == seeded


@pytest.mark.parametrize("inherited", [False, True])
@pytest.mark.parametrize("route", ["items", "extra-args", "run-arg"])
def test_decisions_v2_rig_isolation(tmp_path, monkeypatch, inherited, route):
    isolation = receipt_rig.decisions_home(monkeypatch, tmp_path, inherited)
    rig = fresh_rig(tmp_path, "rig")
    stub_entry(rig)
    row_item_stub(rig)
    if route == "items":
        rig.items = "A"
    elif route == "extra-args":
        rig.extra_args = ["--items", "A"]
    result = rig.run(items="A" if route == "run-arg" else None)
    assert (result.returncode, result.stdout, result.stderr) == (
        0, DIGEST + "\n", RECEIPTS_WARNING + "merge-pr: items: close A (written=1 revision=3)\n")
    assert row_item_calls(rig) == expected_calls("A")
    assert not rig.merges(), "the shell must leave merging to the entry"
    assert not (rig.dir / receipt_rig.DECISIONS_LOG).exists()
    receipt_rig.assert_decisions_home(isolation)


def decisions_v2_direct_env(monkeypatch, tmp_path):
    path = tmp_path / "state" / "decisions"
    monkeypatch.setenv("MERGE_PR_DECISIONS_LOG", str(path))
    monkeypatch.setenv("MERGE_PR_DECISIONS_ID", "a" * 32)
    monkeypatch.setenv("MERGE_PR_DECISIONS_URL", URL)
    monkeypatch.setenv("MERGE_PR_DECISIONS_HEAD", SHA)
    return path


@pytest.mark.parametrize("size", [100012, 131072, 131073])
def test_decisions_v2_capture_cap(decisions_module, tmp_path, monkeypatch, capsys, size):
    import base64
    path = decisions_v2_direct_env(monkeypatch, tmp_path)
    # The first case is a 100000-byte UTF-8 proposal, including multibyte text.
    payload = b"DECISIONS: " + (("é" * 50000).encode() if size == 100012 else b"x" * (size - 12)) + b"\n"
    assert len(payload) == size
    monkeypatch.setattr(decisions_module, "_run", lambda argv, *, timeout: subprocess.CompletedProcess(
        argv, 0, payload, b"not persisted"))
    assert decisions_module.main(["unused", "A", SHA, "", "harness"]) == 0
    assert capsys.readouterr() == ("ok\n", "")
    decisions_module.main(["--confirm", "a" * 32, URL, SHA])
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    if size > 131072:
        assert [row["kind"] for row in rows] == ["confirm"]
    else:
        assert [row["kind"] for row in rows] == ["observe", "confirm"]
        assert base64.b64decode(rows[0]["reads"][0]["stdout_b64"]) == payload


@pytest.mark.parametrize("case", ["partial", "zero", "error", "torn", "modes", "fifo", "flags"])
def test_decisions_v2_writer_syscalls(decisions_module, tmp_path, monkeypatch, case):
    path = decisions_v2_direct_env(monkeypatch, tmp_path)
    writes, opens, closes = [], [], []
    real_write, real_open, real_close = os.write, os.open, os.close
    if case != "modes":
        path.parent.mkdir()
    if case == "torn":
        path.write_bytes(b"torn")
    if case == "fifo":
        os.mkfifo(path)
        # Some kernels reject FIFO flock before write. Isolate the regular-file
        # guard from that incidental protection; open and write still forward.
        def fifo_lock(fd, flags):
            assert stat.S_ISFIFO(os.fstat(fd).st_mode)
            assert flags == decisions_module.fcntl.LOCK_EX | decisions_module.fcntl.LOCK_NB
        monkeypatch.setattr(decisions_module.fcntl, "flock", fifo_lock)

    def writing(fd, data):
        writes.append(bytes(data))
        if case == "partial" and len(writes) == 1:
            return real_write(fd, data[:7])
        if case == "zero":
            if len(writes) > 1:
                raise OSError("zero loop")
            return 0
        if case == "error":
            if len(writes) == 1:
                real_write(fd, data[:7])
            raise OSError("injected")
        return real_write(fd, data)

    def opening(name, flags, mode):
        fd = real_open(name, flags, mode)
        opens.append((name, flags, mode, os.fstat(fd)))
        return fd

    def closing(fd):
        closes.append(fd)
        real_close(fd)

    monkeypatch.setattr(decisions_module.os, "write", writing)
    monkeypatch.setattr(decisions_module.os, "open", opening)
    monkeypatch.setattr(decisions_module.os, "close", closing)
    old = os.umask(0)
    try:
        decisions_module.write_record("confirm", "a" * 32, URL, SHA)
    finally:
        os.umask(old)
    assert len(opens) == len(closes) == 1
    assert opens[0][1] == (
        os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    if case == "fifo":
        assert writes == [], "nonregular descriptors must never reach os.write"
        return
    if case == "zero":
        assert len(writes) == 1 and path.read_bytes() == b""
        return
    if case == "error":
        assert path.read_bytes() == writes[0][:7], "failed append must preserve its fragment"
        return
    data = path.read_bytes()
    if case == "torn":
        assert data.startswith(b"torn\n"), "new record must follow a torn-tail separator"
        data = data[5:]
    assert data.endswith(b"\n")
    assert json.loads(data)["kind"] == "confirm"
    if case == "partial":
        assert len(writes) == 2, "append must finish short writes"
    if case == "modes":
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("args", [
    [], ["id"], ["a" * 32, URL], ["a" * 32, URL, SHA, "extra"],
    ["A" * 32, URL, SHA], ["a" * 32, "invalid", SHA], ["a" * 32, URL, "bad"],
])
def test_decisions_v2_confirm_invalid_is_silent(decisions_module, tmp_path, monkeypatch, capsys, args):
    path = decisions_v2_direct_env(monkeypatch, tmp_path)
    monkeypatch.setattr(decisions_module, "_run", lambda argv: pytest.fail("confirm invoked guard"))
    assert decisions_module.main(["--confirm", *args]) == 0
    assert capsys.readouterr() == ("", "")
    assert not path.exists() and not path.parent.exists()


@pytest.mark.parametrize("override", [None, "", "relative", "absolute", "~/literal"])
def test_decisions_v2_path_resolution(decisions_module, tmp_path, monkeypatch, override):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    if override is None:
        monkeypatch.delenv("MERGE_PR_DECISIONS_LOG", raising=False)
    else:
        monkeypatch.setenv("MERGE_PR_DECISIONS_LOG",
                           str(tmp_path / "absolute") if override == "absolute" else override)
    expected = (tmp_path / override if override else
                home / ".local/state/merge-pr/decisions-shadow-v2.jsonl")
    decisions_module.main(["--confirm", "a" * 32, URL, SHA])
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [expected]
    before = expected.read_bytes()
    monkeypatch.delenv("HOME")
    monkeypatch.setenv("MERGE_PR_DECISIONS_LOG", "")
    assert decisions_module.log_path() is None
    assert decisions_module.main(["--confirm", "a" * 32, URL, SHA]) == 0
    assert expected.read_bytes() == before


def test_decisions_v2_capture_bookkeeping_failure(decisions_module, tmp_path, monkeypatch, capsys):
    path = decisions_v2_direct_env(monkeypatch, tmp_path)
    class Answer:
        returncode = 0
        stderr = b""
        accesses = 0

        @property
        def stdout(self):
            self.accesses += 1
            if self.accesses == 1:
                raise RuntimeError("capture only")
            return b"DECISIONS: valid\n"

    calls = []
    def run(argv, *, timeout):
        calls.append(argv)
        return Answer()
    monkeypatch.setattr(decisions_module, "_run", run)
    assert decisions_module.main(["unused", "A", SHA, "", "harness"]) == 0
    assert capsys.readouterr() == ("ok\n", "")
    assert len(calls) == 1 and not path.exists()


@pytest.mark.parametrize("enabled", [False, True])
def test_decisions_v2_absolute_argv(decisions_module, tmp_path, monkeypatch, capsys, enabled):
    path = decisions_v2_direct_env(monkeypatch, tmp_path)
    if not enabled:
        monkeypatch.setenv("MERGE_PR_DECISIONS_LOG", "")
        monkeypatch.setenv("HOME", "")
    calls = []
    helper = str(tmp_path / "absolute-helper.sh")
    def runner(argv, *, timeout):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"DECISIONS: unchanged \r\n", b"")
    monkeypatch.setattr(decisions_module, "_run", runner)
    assert decisions_module.main([helper, "A,B", SHA, OTHER, "harness"]) == 0
    assert capsys.readouterr() == ("ok\n", "")
    assert calls == [
        ["bash", helper, "decisions-show", item, "--head", head,
         "--harness", "harness", "--agent", "merge-pr"]
        for item in ("A", "B") for head in (SHA, OTHER)]
    assert path.exists() == enabled


@pytest.mark.parametrize("field", ["id", "url", "head"])
def test_decisions_v2_invalid_metadata_never_encodes(decisions_module, tmp_path, monkeypatch, field):
    path = decisions_v2_direct_env(monkeypatch, tmp_path)
    metadata = dict(id="a" * 32, url=URL, head=SHA)
    metadata[field] = "invalid"
    calls = []
    encode = decisions_module.base64.b64encode
    def encoded(raw):
        calls.append(raw)
        return encode(raw)
    monkeypatch.setattr(decisions_module.base64, "b64encode", encoded)
    decisions_module.write_record("observe", metadata["id"], metadata["url"], metadata["head"],
                                  items=["A"], approved=SHA, carried="",
                                  reads=[("A", SHA, 0, b"DECISIONS: accepted\n")])
    assert calls == [], "invalid metadata must disable encoding, not only appending"
    assert not path.exists()
