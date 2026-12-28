from __future__ import annotations

from dataclasses import dataclass
import ast
import importlib.util
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import warnings
from pathlib import Path

import pytest

import receipt_rig


ROOT = Path(__file__).resolve().parents[2]
# Resolved before any fixture puts a git shim first on PATH.
REAL_GIT = shutil.which("git")
SCRIPT = Path(os.environ.get("ROLL_LAND_SCRIPT", ROOT / "scripts" / "roll-land.sh"))
# The PR head when roll-land flips the PR ready: the head it certifies.
READY_HEAD = "a" * 40
# Another sha: a head pushed later, or a run on some other commit.
LATER_HEAD = "c" * 40
READY_AT = "2026-10-10T13:00:00Z"
BEFORE_READY_AT = "2026-10-10T12:59:59Z"
SECOND_READY_AT = "2026-10-11T13:00:00Z"
CI_PATH = ".github/workflows/ci.yml"
CI_WORKFLOW = {"id": 10, "name": "CI", "state": "active", "path": CI_PATH}
BODY = """## Decision records
D1: certify CI on the head the READY flip leaves unchanged because the review receipts name it
Harness: test
Built-By: test
"""
# A PR already ready when roll-land starts: only the run that flips it
# certifies, so a rerun refuses by name.
RERUN_REFUSAL = (
    "roll-land: roll_land_rerun_requires_reflip: PR 42 is already ready; only "
    "the run that flips it ready certifies. Fix: gh pr ready 42 --repo "
    "owner/repo --undo, then rerun roll-land"
)
# Every exit after the flip that prints no MERGE-ASK.
NOT_CERTIFIED = (
    "roll-land: not certified: PR 42 is ready, and only the run that flips it "
    "ready certifies. Fix: gh pr ready 42 --repo owner/repo --undo, then rerun "
    "roll-land"
)
# The flip run's CI wait ran out with CI on the flipped head still pending.
STILL_PENDING = (
    "roll-land: not certified; CI still pending on the current PR head sha "
    "{head} after {minutes} min"
)


# Stub data the fixture's shims read, passed to them through files and never
# through an exec. Every exec carries its arguments and environment, and Linux
# refuses one string longer than MAX_ARG_STRLEN (32 pages: 128 KiB with 4 KiB
# pages) with E2BIG, "Argument list too long", whatever ARG_MAX allows; the
# real ci.yml and skills-ci.yml together pass that. _bash_run writes each of
# these variables to <dir>/<name> and names <dir> in ROLL_LAND_STUB_DIR; the
# gh and git shims load them into their own environment before reading it.
# GIT_HEAD_FILES stays in the environment, since git's proof environment
# drops it by design.
STUB_FILE_KEYS = (
    "GH_RUNS", "GH_RUNS_SEQUENCE", "GH_RUNS_PAGES", "GH_RUN_JOBS", "GH_WORKFLOWS",
    "GH_TIMELINE", "GH_COMPARE_FILES", "GH_STATE_STEPS", "GH_STATE_AFTER_WAIT",
    "GH_IDENTITY_STEPS", "GH_PULLS_EXTRA", "ROLL_LAND_WORKFLOW_TEXTS",
    "ROLL_LAND_EXTRA_BLOBS", "ROLL_LAND_HEAD_FILES",
)

# The most one argument or one environment entry handed to bash may hold.
# Far under any platform's per-string limit, so a fixture that grows toward
# it fails here, on every platform, before a runner refuses the exec.
EXEC_STRING_BUDGET = 32 * 1024


def _exec_budget_problems(argv: list, env: dict) -> list:
    """Each argument or environment entry of one exec over EXEC_STRING_BUDGET bytes."""
    problems = [
        "argument %d is %d bytes" % (index, len(os.fsencode(arg)))
        for index, arg in enumerate(argv)
        if len(os.fsencode(arg)) > EXEC_STRING_BUDGET
    ]
    problems += [
        "environment %s is %d bytes" % (key, len(os.fsencode("%s=%s" % (key, value))))
        for key, value in sorted(env.items())
        if len(os.fsencode("%s=%s" % (key, value))) > EXEC_STRING_BUDGET
    ]
    return problems


def _bash_run(argv: list, env: dict, stub_parent: Path, **kwargs) -> subprocess.CompletedProcess:
    """subprocess.run of bash with the stub data in files under `stub_parent`.

    Each STUB_FILE_KEYS variable in `env` moves to a file in a new directory
    under `stub_parent`, which ROLL_LAND_STUB_DIR names; the exec then must
    hold no argument or environment entry over EXEC_STRING_BUDGET.
    """
    env = dict(env)
    stub_dir = Path(tempfile.mkdtemp(prefix="stub-env-", dir=stub_parent))
    for key in STUB_FILE_KEYS:
        if key in env:
            (stub_dir / key).write_text(env.pop(key), encoding="utf-8")
    env["ROLL_LAND_STUB_DIR"] = str(stub_dir)
    problems = _exec_budget_problems(argv, env)
    assert not problems, "exec over the %d-byte budget: %s" % (EXEC_STRING_BUDGET, problems)
    return subprocess.run(argv, env=env, **kwargs)


GH_SHIM = r"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

# The fixture's stub data arrives as files, one per variable, in the
# directory ROLL_LAND_STUB_DIR names (_bash_run writes them): loaded here into
# this process's own environment, never into one an exec carries.
_stub_dir = os.environ.get("ROLL_LAND_STUB_DIR")
if _stub_dir:
    for _name in sorted(os.listdir(_stub_dir)):
        with open(os.path.join(_stub_dir, _name), encoding="utf-8") as _handle:
            os.environ[_name] = _handle.read()

args = sys.argv[1:]
joined = " ".join(args)
ready = Path(os.environ["GH_READY_STATE"])
remote_head = Path(os.environ["GIT_REMOTE_HEAD_STATE"])
with Path(os.environ["GH_CALL_LOG"]).open("a", encoding="utf-8") as log:
    log.write(joined + "\n")


def move_head(sha):
    # A push the fixture makes mid-run.
    remote_head.write_text(sha + "\n", encoding="utf-8")


def counted(count_env):
    count_file = Path(os.environ[count_env])
    count = 1
    if count_file.exists():
        count = int(count_file.read_text(encoding="utf-8")) + 1
    count_file.write_text(str(count), encoding="utf-8")
    return count


# GH_*_FAIL_AT ("N" or "N,M,...") fails those reads of a kind: a transient
# GitHub error.
def fail_at(count_env, fail_env, what):
    count = counted(count_env)
    if str(count) in os.environ.get(fail_env, "").split(","):
        print(f"gh: {what} failed", file=sys.stderr)
        raise SystemExit(1)
    return count


if args[:2] == ["pr", "view"]:
    fields = args[args.index("--json") + 1]
    if "--jq" in args:
        print(os.environ["GH_BODY"])
    elif fields == "body":
        print(json.dumps({"body": os.environ["GH_BODY"]}))
    elif fields == "isDraft,headRefOid,headRefName":
        print(json.dumps({
            "isDraft": not ready.exists(),
            "headRefOid": remote_head.read_text(encoding="utf-8").strip(),
            "headRefName": "fixture/head",
        }))
    else:
        merge_state = os.environ.get("GH_MERGE_STATE", "CLEAN")
        # GH_FULL_VIEW_FAIL_AT ("N" or "N,M,...") fails those reads of the
        # certification field set: one read per poll of the CI wait, then the
        # final head read before MERGE-ASK.
        if fields == "state,isDraft,headRefOid,headRefName,url,mergeStateStatus":
            count = fail_at("GH_FULL_VIEW_COUNT", "GH_FULL_VIEW_FAIL_AT", "pr view")
            # GH_MERGE_STATE_SEQUENCE serves one merge state per read of this
            # field set, in order, the last repeating.
            states = os.environ.get("GH_MERGE_STATE_SEQUENCE")
            if states:
                steps = json.loads(states)
                merge_state = steps[min(count, len(steps)) - 1]
            # TAMPER_BASELINE_JSON rewrites the row's READY baseline after the
            # flip wrote it and just before the certification read.
            tamper = os.environ.get("TAMPER_BASELINE_JSON")
            if tamper is not None and count == 1:
                Path(os.environ["TAMPER_BASELINE_PATH"]).write_text(
                    tamper, encoding="utf-8"
                )
        print(json.dumps({
            "state": "OPEN",
            "isDraft": False,
            "headRefOid": remote_head.read_text(encoding="utf-8").strip(),
            "headRefName": "fixture/head",
            "url": "https://github.com/owner/repo/pull/42",
            "mergeStateStatus": merge_state,
        }))
    raise SystemExit(0)

if args[:2] == ["pr", "edit"]:
    if "--body-file" in args:
        source = Path(args[args.index("--body-file") + 1])
        ready.with_suffix(".body").write_bytes(source.read_bytes())
    raise SystemExit(0)
if args[:2] == ["pr", "ready"]:
    ready.write_text("ready\n", encoding="utf-8")
    # REMOTE_HEAD_AFTER_READY stands in for a push that lands across the flip.
    after = os.environ.get("REMOTE_HEAD_AFTER_READY")
    if after:
        move_head(after)
    raise SystemExit(0)
# The public-optics check reads the PR commits, the account and its comments.
if args == ["api", "user"]:
    print(json.dumps({"login": "builder"}))
    raise SystemExit(0)
if args[:1] == ["api"] and (joined.endswith("/commits") or joined.endswith("/comments")):
    print(json.dumps([[]]))
    raise SystemExit(0)
# The PR timeline, read by merge-pr's READY reader (review_receipts.py
# _ready_time): GH_TIMELINE when a test sets it, else one ready_for_review
# event at READY_AT once the PR is ready.
if args and args[0] == "api" and "/timeline" in joined:
    if "GH_TIMELINE" in os.environ:
        events = json.loads(os.environ["GH_TIMELINE"])
    elif ready.exists():
        events = [{"event": "ready_for_review", "created_at": os.environ["READY_AT"]}]
    else:
        events = []
    print(json.dumps([events]))
    raise SystemExit(0)
# The pull request record that READY reader reads when the timeline has no
# draft-flag event.
if args == ["api", "repos/owner/repo/pulls/42"]:
    print(json.dumps({
        "number": 42, "draft": not ready.exists(), "created_at": "2026-10-01T00:00:00Z",
    }))
    raise SystemExit(0)
# The head branch's pull requests (head_branch_problem): this one, open, and
# GH_PULLS_EXTRA's entries.
if args[:1] == ["api"] and any(arg.startswith("repos/owner/repo/pulls?head=") for arg in args):
    pulls = [{"number": 42, "state": "open", "closed_at": None, "head": {"ref": "fixture/head"}}]
    pulls += json.loads(os.environ.get("GH_PULLS_EXTRA", "[]"))
    print(json.dumps([pulls]))
    raise SystemExit(0)


def catalog():
    # The test's description of each workflow file at the head ({id, name,
    # path}); roll-land reads no workflow catalog, this only names fixture runs.
    return json.loads(os.environ.get("GH_WORKFLOWS", "[]"))


# GitHub's run object carries its workflow's path and name, and a completed
# run its conclusion. A fixture run that leaves any out gets them here: the
# path and name of the GH_WORKFLOWS entry with its workflow_id, and success
# once it is completed (none before). A fixture that sets a key keeps its own
# value.
def as_github(run):
    run = dict(run)
    for workflow in catalog():
        if workflow.get("id") == run.get("workflow_id"):
            if "path" not in run and isinstance(workflow.get("path"), str):
                run["path"] = workflow["path"]
            if "name" not in run and isinstance(workflow.get("name"), str):
                run["name"] = workflow["name"]
            break
    if "conclusion" not in run:
        run["conclusion"] = "success" if run.get("status") == "completed" else None
    return run


# GH_RUNS_SEQUENCE serves one run list per read of the runs on a head (one per
# verdict call: each poll of the wait, then the final call), in order, the last
# repeating: CI that starts or finishes while roll-land waits. REMOTE_HEAD
# stands in for the PR head the fixture holds when CI is read.
def served_runs(count):
    sequence = os.environ.get("GH_RUNS_SEQUENCE")
    if sequence:
        steps = json.loads(sequence)
        runs = steps[min(max(count, 1), len(steps)) - 1]
    else:
        runs = json.loads(os.environ["GH_RUNS"])
    current = remote_head.read_text(encoding="utf-8").strip()
    for run in runs:
        if run.get("head_sha") == "REMOTE_HEAD":
            run["head_sha"] = current
    return [as_github(run) for run in runs]


# merge-pr's direct-path verdict (merge_pr_runs.bound_runs_verdict, called by
# roll_land_required.py --runs-verdict) reads the runs on a head and each run's
# jobs itself (gh api --paginate --slurp <endpoint>). The runs are kept to the
# head as GitHub's head_sha filter keeps them; GH_RUNS_PAGES, when set,
# replaces the whole response (a malformed page). A run's jobs are GH_RUN_JOBS'
# entry for it, else one successful job.
if args[:3] == ["api", "--paginate", "--slurp"] and len(args) == 4 and "/actions/runs" in args[3]:
    endpoint = args[3]
    if endpoint.endswith("/jobs?per_page=100"):
        run_id = endpoint.split("/actions/runs/", 1)[1].split("/", 1)[0]
        jobs = json.loads(os.environ.get("GH_RUN_JOBS", "{}")).get(
            run_id, [{"name": "skills test suites", "conclusion": "success"}]
        )
        print(json.dumps([{"jobs": jobs}]))
        # REMOTE_HEAD_AFTER_JOBS_READ stands in for a push that lands while CI
        # is being certified.
        during = os.environ.get("REMOTE_HEAD_AFTER_JOBS_READ")
        if during:
            move_head(during)
        raise SystemExit(0)
    if "/actions/runs?head_sha=" in endpoint:
        count = fail_at("GH_RUNS_COUNT", "GH_RUNS_FAIL_AT", "runs read")
        sha = endpoint.split("head_sha=", 1)[1].split("&", 1)[0]
        if "GH_RUNS_PAGES" in os.environ:
            print(os.environ["GH_RUNS_PAGES"])
        else:
            runs = [run for run in served_runs(count) if run.get("head_sha") == sha]
            print(json.dumps([{"workflow_runs": runs}]))
        # REMOTE_HEAD_AFTER_RUNS_CALL ("N:sha") stands in for a push that
        # lands while roll-land waits, just after its Nth read of the runs.
        after_runs = os.environ.get("REMOTE_HEAD_AFTER_RUNS_CALL")
        if after_runs:
            at, moved = after_runs.split(":", 1)
            if count == int(at):
                move_head(moved)
        raise SystemExit(0)

# The PR state merge-pr.sh reads and the changed files of its comparison,
# both read by roll_land_required.py: before the flip, again after the flip's
# read-back, and again inside every verdict call (each poll, then the final
# call). GH_COMPARE_FILES ([[filename, previous_filename], ...]) is the file
# list when a test sets it, else one file that every workflow with no paths
# filter runs on. GH_CHANGED_FILES overrides the changedFiles count,
# GH_STATE_HEAD the head the state names; GH_STATE_FAIL and GH_COMPARE_FAIL
# fail the reads. GH_STATE_STEPS ([{field: value}, ...]) serves one step per
# read of the PR state, in order, the last repeating; GH_STATE_AFTER_WAIT
# ({field: value}) is the step once roll-land has read the runs at least once.
# A step's fields: head, base (baseRefName), default (the default branch),
# base_oid (baseRefOid), changed (changedFiles), files (the compare file
# list), state_fail and compare_fail. The compare read that follows a state
# read uses that read's step.
def state_step():
    count_file = Path(os.environ["GH_STATE_COUNT"])
    count = int(count_file.read_text(encoding="utf-8")) if count_file.exists() else 0
    after_wait = os.environ.get("GH_STATE_AFTER_WAIT")
    if after_wait and Path(os.environ["GH_RUNS_COUNT"]).exists():
        return json.loads(after_wait)
    steps = os.environ.get("GH_STATE_STEPS")
    if not steps or count == 0:
        return {}
    steps = json.loads(steps)
    return steps[min(count, len(steps)) - 1]


def compare_files():
    step = state_step()
    if "files" in step:
        return step["files"]
    if "GH_COMPARE_FILES" in os.environ:
        return json.loads(os.environ["GH_COMPARE_FILES"])
    return [["scripts/roll-land.sh", None]]


# merge-pr.sh's identity query (merge_pr_runs.DIRECT_PATH_IDENTITY_QUERY),
# read by roll_land_required.py --pin-identity once after the read-back (read
# 1) and by every verdict call after it. GitHub answers the fields the query
# names: headRepository and headRefOid only when it asks for them.
# GH_IDENTITY_STEPS ([{field: value}, ...]) serves one step per read, the last
# repeating; a step's fields: branch, repository, head.
if args[:2] == ["api", "graphql"] and any(
    arg.startswith("query=") and "headRefName" in arg and "changedFiles" not in arg for arg in args
):
    count = fail_at("GH_IDENTITY_COUNT", "GH_IDENTITY_FAIL_AT", "identity read")
    query = [arg for arg in args if arg.startswith("query=")][0]
    steps = json.loads(os.environ.get("GH_IDENTITY_STEPS", "[{}]"))
    step = steps[min(count, len(steps)) - 1]
    pull = {
        "headRefName": step.get("branch", "fixture/head"),
        "labels": {"totalCount": 0, "nodes": []},
    }
    if "headRepository{nameWithOwner}" in query:
        pull["headRepository"] = {"nameWithOwner": step.get("repository", "owner/repo")}
    if "headRefOid" in query:
        pull["headRefOid"] = step.get("head") or remote_head.read_text(encoding="utf-8").strip()
    print(json.dumps({"data": {"repository": {"pullRequest": pull}}}))
    raise SystemExit(0)
if args[:2] == ["api", "graphql"] and any(
    arg.startswith("query=") and "changedFiles" in arg for arg in args
):
    count_file = Path(os.environ["GH_STATE_COUNT"])
    count = int(count_file.read_text(encoding="utf-8")) if count_file.exists() else 0
    count_file.write_text(str(count + 1), encoding="utf-8")
    step = state_step()
    if os.environ.get("GH_STATE_FAIL") or step.get("state_fail"):
        print("gh: graphql failed", file=sys.stderr)
        raise SystemExit(1)
    changed = step.get("changed") or os.environ.get("GH_CHANGED_FILES")
    print(json.dumps({"data": {"repository": {
        "defaultBranchRef": {"name": step.get("default", "main")},
        "pullRequest": {
            "headRefOid": step.get("head")
            or os.environ.get("GH_STATE_HEAD")
            or remote_head.read_text(encoding="utf-8").strip(),
            "baseRefName": step.get("base", "main"),
            "baseRefOid": step.get("base_oid", "b" * 40),
            "state": "OPEN",
            "isDraft": not ready.exists(),
            "body": "",
            "changedFiles": int(changed) if changed else len(compare_files()),
        },
    }}}))
    # REMOTE_HEAD_AFTER_READ_BACK stands in for a push that lands after the
    # post-flip read-back and the required-set read that follows it, and
    # before the head read CI is certified on.
    after_read_back = os.environ.get("REMOTE_HEAD_AFTER_READ_BACK")
    if after_read_back and ready.exists():
        move_head(after_read_back)
    raise SystemExit(0)
if args[:2] == ["api", "--jq"] and "/compare/" in joined:
    if os.environ.get("GH_COMPARE_FAIL") or state_step().get("compare_fail"):
        print("gh: compare failed", file=sys.stderr)
        raise SystemExit(1)
    for entry in compare_files():
        print(json.dumps(entry))
    raise SystemExit(0)

print(f"unexpected gh call: {joined}", file=sys.stderr)
raise SystemExit(97)
"""

GIT_SHIM = r"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

# The fixture's stub data arrives as files, one per variable, in the
# directory ROLL_LAND_STUB_DIR names (_bash_run writes them): loaded here into
# this process's own environment, never into one an exec carries.
_stub_dir = os.environ.get("ROLL_LAND_STUB_DIR")
if _stub_dir:
    for _name in sorted(os.listdir(_stub_dir)):
        with open(os.path.join(_stub_dir, _name), encoding="utf-8") as _handle:
            os.environ[_name] = _handle.read()

args = sys.argv[1:]
# roll_land_required.py and review_receipts.py read the row worktree under
# git's proof environment, which drops every GIT_* variable. Those reads
# answer here: the git directory, then the workflow files at the head, from
# ROLL_LAND_WORKFLOW_TEXTS ({path: text}) when a test sets it, else one
# workflow with no filter (it runs on every pull request, ready_for_review
# among its types, so the READY flip starts it), named as its
# GH_WORKFLOWS entry names it, per workflow path in GH_WORKFLOWS that the
# commit holds (ROLL_LAND_HEAD_FILES, GIT_HEAD_FILES under a name the proof
# environment keeps), as a real tree holds only its own files.
# ROLL_LAND_EXTRA_BLOBS ({path: text}) adds other files at the head (a suite
# inventory). ROLL_LAND_GIT_DIR_FAIL fails the git directory read.
if args[:2] == ["-c", "core.hooksPath=/dev/null"]:
    rest = args[2:]
    if rest[:1] == ["-C"] and rest[2:] == ["rev-parse", "--absolute-git-dir"]:
        if os.environ.get("ROLL_LAND_GIT_DIR_FAIL"):
            print("fatal: not a git repository", file=sys.stderr)
            raise SystemExit(128)
        print(rest[1] + "/.git")
        raise SystemExit(0)
    if rest[:1] == ["--git-dir"]:
        rest = rest[2:]
        if "ROLL_LAND_WORKFLOW_TEXTS" in os.environ:
            texts = json.loads(os.environ["ROLL_LAND_WORKFLOW_TEXTS"])
        else:
            texts = {}
            commit = rest[2].split(":", 1)[0] if len(rest) > 2 else ""
            held = None
            if "ROLL_LAND_HEAD_FILES" in os.environ:
                held = json.loads(os.environ["ROLL_LAND_HEAD_FILES"]).get(commit, [])
            for workflow in json.loads(os.environ.get("GH_WORKFLOWS", "[]")):
                path = workflow.get("path")
                if (
                    isinstance(path, str)
                    and path.startswith(".github/workflows/")
                    and "/" not in path[len(".github/workflows/"):]
                    and path.endswith((".yml", ".yaml"))
                    and (held is None or path in held)
                ):
                    name = workflow.get("name")
                    title = "name: %s\n" % json.dumps(name) if isinstance(name, str) else ""
                    texts[path] = (
                        title + "on:\n  pull_request:\n"
                        "    types: [opened, synchronize, reopened, ready_for_review]\n"
                    )
        blobs = dict(texts)
        blobs.update(json.loads(os.environ.get("ROLL_LAND_EXTRA_BLOBS", "{}")))
        if rest[:2] == ["ls-tree", "-z"] and rest[3:] == ["--", ".github/workflows/"]:
            for path in sorted(texts):
                sys.stdout.write("100644 blob %s\t%s\0" % ("0" * 40, path))
            raise SystemExit(0)
        if rest[:2] == ["ls-tree", "-z"] and rest[3:] == ["--", ".github/workflows"]:
            if texts:
                sys.stdout.write("040000 tree %s\t.github/workflows\0" % ("0" * 40))
            raise SystemExit(0)
        if rest[:2] == ["cat-file", "blob"] and len(rest) == 3:
            path = rest[2].split(":", 1)[-1]
            if path in blobs:
                sys.stdout.write(blobs[path])
                raise SystemExit(0)
            raise SystemExit(128)
    print(f"unexpected proof git call: {args}", file=sys.stderr)
    raise SystemExit(97)
if args[:1] == ["-C"]:
    args = args[2:]
local_head = Path(os.environ["GIT_LOCAL_HEAD_STATE"])
remote_head = Path(os.environ["GIT_REMOTE_HEAD_STATE"])
pushed = Path(os.environ["GIT_PUSHED_STATE"])

# The example body describes a new shell entry point in the proposed diff.
if args == ["diff", "--unified=0", "origin/main..HEAD", "--"]:
    print("diff --git a/scripts/export.sh b/scripts/export.sh\n"
          "new file mode 100755\n+#!/bin/sh")
    raise SystemExit(0)
if args == ["diff", "--name-status", "-z", "-M", "origin/main..HEAD", "--"]:
    sys.stdout.write("A\0scripts/export.sh\0")
    raise SystemExit(0)
if args[:2] == ["status", "--porcelain"]:
    raise SystemExit(0)
if args[:2] == ["rev-parse", "HEAD"]:
    print(local_head.read_text(encoding="utf-8").strip())
    raise SystemExit(0)
if args[:1] == ["push"]:
    source, destination = args[-1].split(":", 1)
    if destination != "refs/heads/fixture/head":
        print(f"unexpected push destination: {destination}", file=sys.stderr)
        raise SystemExit(98)
    # The READY flip must never push; a push is recorded so a test can see it.
    pushed.write_text(source + "\n", encoding="utf-8")
    remote_head.write_text(source + "\n", encoding="utf-8")
    raise SystemExit(0)
print(f"unexpected git call: {args}", file=sys.stderr)
raise SystemExit(97)
"""

# Real git for every call; a successful push also records the pushed sha as
# the PR head the gh shim reports.
GIT_PASSTHROUGH_SHIM = r"""#!/usr/bin/env python3
import os
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
result = subprocess.run([os.environ["REAL_GIT"], *args])
rest = args[2:] if args[:1] == ["-C"] else args
if result.returncode == 0 and rest[:1] == ["push"]:
    source = rest[-1].split(":", 1)[0]
    for state in ("GIT_PUSHED_STATE", "GIT_REMOTE_HEAD_STATE"):
        Path(os.environ[state]).write_text(source + "\n", encoding="utf-8")
raise SystemExit(result.returncode)
"""

ORIGINAL_BASELINE = "original baseline\n"
PLANTED = "planted replacement\n"
QUARANTINE_GLOB = ".ready-baseline.json.quarantine-*"
UMBRELLA = (
    "prior READY baseline path is not a stable regular file; "
    "refusing before READY"
)
UNAVAILABLE_REASON = (
    "roll-land: reason: atomic no-replace rename is unavailable on this "
    "platform or filesystem"
)
# The last lines of the retirement identity check. Code injected right after
# them runs once the quarantined baseline has been verified.
VERIFIED = """\
    ):
        raise OSError("prior READY baseline changed during quarantine")
"""

# Loaded through PYTHONPATH by every python3 the script starts. The race acts
# just before the quarantine rename, whichever call performs it: the audit hook
# catches os.rename (a replacing rename), and a wrapper around the ctypes
# no-replace symbol (renameatx_np or renameat2) catches the primitive. The
# wrapper does not rely on the ctypes.call_function audit event, which a
# foreign-function call does not raise on every platform.
RACE_SITECUSTOMIZE = r'''
import errno, os, stat, sys
MODE = os.environ.get("ROLL_LAND_RACE_MODE", "")
LOG = os.environ.get("ROLL_LAND_RACE_LOG", "")
RACE_DIR = os.environ.get("ROLL_LAND_RACE_DIR", "")
PREFIX = ".ready-baseline.json.quarantine-"
_busy = False

def _log(line):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")

def _write_new(dir_fd, name, text):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dir_fd)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)

def _plant(dir_fd, destination):
    try:
        os.unlink(destination, dir_fd=dir_fd)
    except FileNotFoundError:
        pass
    _write_new(dir_fd, destination, "planted replacement\n")
    _log("planted " + destination)

def _swap_source(dir_fd, destination):
    os.rename(
        "ready-baseline.json", "retirement-original.json",
        src_dir_fd=dir_fd, dst_dir_fd=dir_fd,
    )
    _write_new(dir_fd, "ready-baseline.json", "swapped baseline\n")
    _log("swapped " + destination)

def _plant_at_create():
    # Runs just before the new baseline is created, after retirement.
    path = os.path.join(RACE_DIR, "ready-baseline.json")
    if MODE == "symlink-at-create":
        os.symlink(os.environ["ROLL_LAND_RACE_OUTSIDE"], path)
        _log("symlinked-at-create")
    else:
        _write_new(None, path, "planted replacement\n")
        _log("planted-at-create")

def _hook(name, args):
    global _busy
    if _busy or not MODE:
        return
    if (
        MODE in ("plant-at-create", "symlink-at-create")
        and name == "open"
        and args[0] == "ready-baseline.json"
        and isinstance(args[2], int)
        and args[2] & os.O_CREAT
    ):
        _busy = True
        try:
            _plant_at_create()
        finally:
            _busy = False
        return
    if name in ("os.rename", "os.replace") and args[0] == "ready-baseline.json":
        _log("replacing-rename " + str(args[1]))
    if MODE == "missing-primitive" and name == "ctypes.dlsym":
        if args[1] in ("renameatx_np", "renameat2"):
            raise AttributeError(args[1])
    if MODE not in ("plant", "plant-then-fail", "swap-source"):
        return
    if name != "os.rename":
        return
    source, destination, source_dir_fd, destination_dir_fd = args
    if (
        source == "ready-baseline.json"
        and isinstance(destination, str)
        and destination.startswith(PREFIX)
    ):
        _race_at_rename(destination_dir_fd, destination)

def _race_at_rename(dir_fd, destination):
    global _busy
    _busy = True
    try:
        if MODE == "swap-source":
            _swap_source(dir_fd, destination)
        else:
            _plant(dir_fd, destination)
    finally:
        _busy = False
    if MODE == "plant-then-fail":
        raise OSError(errno.EIO, "injected rename failure")

sys.addaudithook(_hook)

if MODE in ("plant", "plant-then-fail", "swap-source"):
    import ctypes
    _real_race_cdll = ctypes.CDLL

    class _RacedRename:
        # The caller sets argtypes and restype on this object; they land on
        # the real symbol, and every call is forwarded to it.
        def __init__(self, real):
            object.__setattr__(self, "_real", real)

        def __getattr__(self, attribute):
            return getattr(self._real, attribute)

        def __setattr__(self, attribute, value):
            setattr(self._real, attribute, value)

        def __call__(self, *call_args):
            if (
                len(call_args) >= 4
                and call_args[1] == b"ready-baseline.json"
                and isinstance(call_args[3], bytes)
                and call_args[3].startswith(PREFIX.encode())
            ):
                _race_at_rename(call_args[2], call_args[3].decode())
            return self._real(*call_args)

    class _RacedLibrary:
        def __init__(self, real):
            self._real = real

        def __getattr__(self, attribute):
            value = getattr(self._real, attribute)
            if attribute in ("renameatx_np", "renameat2"):
                return _RacedRename(value)
            return value

    def _raced_cdll(*cdll_args, **cdll_kwargs):
        return _RacedLibrary(_real_race_cdll(*cdll_args, **cdll_kwargs))

    ctypes.CDLL = _raced_cdll

if MODE == "unknown-os":
    import platform
    platform.system = lambda: "Plan9"

if MODE == "unsupported-errno":
    import ctypes
    _real_cdll = ctypes.CDLL

    class _Unsupported:
        argtypes = None
        restype = None

        def __call__(self, *call_args):
            _log("no-replace-call")
            return -1

    class _Library:
        def __init__(self, real):
            self._real = real

        def __getattr__(self, attribute):
            if attribute in ("renameatx_np", "renameat2"):
                return _Unsupported()
            return getattr(self._real, attribute)

    def _cdll(*cdll_args, **cdll_kwargs):
        return _Library(_real_cdll(*cdll_args, **cdll_kwargs))

    ctypes.CDLL = _cdll
    ctypes.get_errno = lambda: errno.ENOTSUP

if MODE == "swap-then-fail-fsync":
    # After the exclusive create: rename the created inode aside, plant a
    # file at its name, then fail the fsync of the created file.
    _real_fsync = os.fsync

    def _fsync(fd):
        held = os.fstat(fd)
        path = os.path.join(RACE_DIR, "ready-baseline.json")
        if stat.S_ISREG(held.st_mode):
            try:
                current = os.stat(path, follow_symlinks=False)
            except FileNotFoundError:
                current = None
            if current is not None and (current.st_dev, current.st_ino) == (
                held.st_dev, held.st_ino
            ):
                os.rename(path, os.path.join(RACE_DIR, "created-aside.json"))
                _write_new(None, path, "planted replacement\n")
                _log("swapped-at-fsync")
                raise OSError(errno.EIO, "injected fsync failure")
        return _real_fsync(fd)

    os.fsync = _fsync
'''


@dataclass
class Fixture:
    env: dict[str, str]
    scratch: Path
    job: Path
    ready: Path
    pushed: Path
    local_head: Path
    remote_head: Path
    run_views: Path
    calls: Path
    sleeps: Path
    # The roll-land.sh copy every run uses, and the review runner's store
    # its READY gate reads, <scratch>/receipts.
    script: Path
    store: Path


def _run(
    run_id: int,
    head: str,
    *,
    workflow_id: int = 10,
    created_at: str = "2026-10-10T14:00:01Z",
) -> dict[str, object]:
    """A completed run on `head`, bound to this pull request as merge-pr binds runs.

    A pull_request run of the PR's head branch (fixture/head) in owner/repo,
    so merge-pr's direct path keeps it. The gh shim adds the workflow's path
    and name (its GH_WORKFLOWS entry) and, once completed, conclusion success,
    unless the run sets them.
    """
    return {
        "id": run_id,
        "workflow_id": workflow_id,
        "status": "completed",
        "head_sha": head,
        "event": "pull_request",
        "head_branch": "fixture/head",
        "head_repository": {"full_name": "owner/repo"},
        "repository": {"full_name": "owner/repo"},
        "run_attempt": 1,
        "created_at": created_at,
        "updated_at": created_at,
    }


def _write_ci_workflow_file(worktree: Path) -> None:
    # Only workflows whose file exists at the certified head are required.
    workflow_file = worktree / CI_PATH
    workflow_file.parent.mkdir(parents=True)
    workflow_file.write_text(
        "name: CI\non:\n  pull_request:\n"
        "    types: [opened, synchronize, reopened, ready_for_review]\n",
        encoding="utf-8",
    )


# The READY gate (CI-FULL-ONCE1): roll-land flips only when the head it read
# just before the flip holds a clean two-family receipt pair in
# <scratch>/receipts, read through review_receipts.py ready. That reader
# refuses a store under a temp root, and tmp_path is under one. So every run
# uses a mirror of the toolkit (_toolkit): real copies of roll-land.sh (from
# SCRIPT) and the reader (from RECEIPT_SCRIPTS_UNDER_TEST, as receipt_rig
# reads it), beside a receipt-temp-roots.txt naming only <tmp>/lane-tmp, and
# links to every other file a run reads; TMPDIR is that lane-tmp.
READER_COPIED = ("review_receipts.py", "receipt-sandbox-roots.txt", "receipt-lane-folders.txt")


def _toolkit(tmp_path: Path, name: str, roll_land_text: str) -> Path:
    """A toolkit mirror under tmp_path/name; returns its roll-land.sh."""
    root = tmp_path / name
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    own = {"roll-land.sh", receipt_rig.TEMP_ROOTS_FILE, *READER_COPIED}
    for entry in (ROOT / "scripts").iterdir():
        if entry.name not in own:
            (scripts / entry.name).symlink_to(entry)
    for name in READER_COPIED:
        if receipt_rig.source_lacks(receipt_rig.SOURCE / name):
            continue
        shutil.copy2(receipt_rig.SOURCE / name, scripts / name)
    shutil.copy2(receipt_rig.SOURCE.parent / "guard-paths.json", root / "guard-paths.json")
    shutil.copytree(receipt_rig.SOURCE.parent / "guard-paths.d", root / "guard-paths.d")
    receipt_rig.write_temp_roots(scripts, [tmp_path / receipt_rig.LANE_TMP])
    (root / "skills").symlink_to(ROOT / "skills")
    script = scripts / "roll-land.sh"
    script.write_text(roll_land_text, encoding="utf-8")
    script.chmod(0o755)
    return script


def _write_receipt(
    store: Path, lane: str, model: str, head: str, round_number: int, **change: object
) -> Path:
    """One indexed receipt in the runner's layout, as receipt_rig.Boundary forges them."""
    doc = {
        "lane": lane, "served_model": model, "pr": 42, "pr_repo": "owner/repo",
        "reviewed_head": head, "round": round_number, "verdict": "approved",
        "open_bugs": 0, "result_path": "/dev/null", "tier": "guard",
    }
    doc.update(change)
    path = store / f"pr-42-{lane}-r{round_number}" / "review-run.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(doc).encode("utf-8")
    path.write_bytes(data)
    with (store / "review-run.index").open("a", encoding="utf-8") as handle:
        handle.write(receipt_rig.index_line(store, path, data))
    return path


def _claude_receipt(store: Path, head: str, round_number: int, **change: object) -> Path:
    return _write_receipt(store, "claude-empirical", "claude-opus-5-5", head, round_number, **change)


def _sol_receipt(store: Path, head: str, round_number: int, **change: object) -> Path:
    return _write_receipt(store, "sol", "gpt-5.6-sol", head, round_number, **change)


# The READY path reads the row's builder and decision facts from its ledger
# item (row-item.sh facts, LEDGER_DB), never from the PR body. Every run has a
# ledger under its tmp_path, never the home ledger: by default a copy of one
# template whose item READY holds one builder fact and the decisions-none note,
# and its PR link. Tests that need other facts write a fresh one (_facts_ledger).
ROW_ITEM = ROOT / "scripts" / "row-item.sh"
LEDGER_CLI = ROOT / "scripts" / "ledger"
PR_URL = "https://github.com/owner/repo/pull/42"
BUILDER_KEY = "row-item:builder:READY:r1:claude-opus-5-5"
BUILDER_TEXT = "built-by: harness=claude model=claude-opus-5-5 requested=- source=seat round=1"
LEDGER_TEMPLATE = "roll-land-ledger-template"


def _ledger_env(db: Path) -> dict[str, str]:
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith("LEDGER_") and key != "ROW_ITEM_TEST_HOOK"
    }
    home = db.parent / "home"
    home.mkdir(parents=True, exist_ok=True)
    env.update(HOME=str(home), LEDGER_DB=str(db))
    return env


def _row_item(db: Path, *args: str) -> None:
    """One real row-item.sh write on `db`."""
    result = subprocess.run(
        ["bash", str(ROW_ITEM), *args, "--harness", "test", "--agent", "fixture"],
        env=_ledger_env(db), capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, (args, result.stdout, result.stderr)


def _ledger_cli(db: Path, *args: str) -> None:
    """One ledger CLI write on `db` (a note under any key, a bare mint)."""
    env = _ledger_env(db)
    env.update(LEDGER_HARNESS="test", LEDGER_AGENT="fixture")
    result = subprocess.run(
        [sys.executable, str(LEDGER_CLI), "--json", "--db", str(db), *args],
        env=env, capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, (args, result.stdout, result.stderr)


def _write_ledger(
    db: Path,
    *,
    item: str = "READY",
    legacy: bool = False,
    builder: bool = True,
    decisions_none: bool = True,
    decided: bool = False,
    pr_links: tuple[str, ...] = (PR_URL,),
    notes: tuple[tuple[str, str, str], ...] = (),
) -> None:
    """A ledger whose row `item` holds the facts named. `legacy` mints rm-<item>,
    which every row-item verb on `item` then resolves to; `notes` are
    (item, key, text) notes planted under that exact key."""
    db.parent.mkdir(parents=True, exist_ok=True)
    if legacy:
        _ledger_cli(db, "new", "--type=ticket", f"--id=rm-{item}", f"--title=legacy {item}")
    else:
        _row_item(db, "ensure", item, "--title", f"row {item}", "--source", f"row:{item}")
    if builder:
        _row_item(
            db, "builder", item, "--round", "1", "--built-by", "claude-opus-5-5",
            "--harness-label", "claude",
        )
    if decisions_none:
        _row_item(db, "decisions-none", item)
    if decided:
        _row_item(db, "note", item, "--key", "d1", "decided: keep the retry bound at three")
    for url in pr_links:
        _row_item(db, "link-pr", item, url)
    for note_item, note_key, text in notes:
        _ledger_cli(db, "note", "--idempotency-key", note_key, note_item, text)
    # Proposals are separate from decision facts. Seed both review heads for
    # existing READY/carry tests; preparation-specific tests use a fresh row.
    for head in (READY_HEAD, LATER_HEAD):
        _row_item(db, "decisions-propose", item, "--head", head, "--value",
                  "none — no material decision this build (builder-attested, transcribed 2026-10-10)")


def _default_ledger(tmp_path: Path) -> Path:
    """A copy of the session's template ledger under tmp_path; returns its path.

    The template is written once per session beside the session's test folders
    (pytest's base temp), so the many runs that need only the default facts
    copy three files instead of writing a ledger each.
    """
    template = tmp_path.parent / LEDGER_TEMPLATE
    done = template / "done"
    if not done.exists():
        _write_ledger(template / "ledger.db")
        done.write_text("ok\n", encoding="utf-8")
    copy = tmp_path / "ledger"
    copy.mkdir()
    for entry in template.iterdir():
        if entry.is_file() and entry.name.startswith("ledger.db"):
            shutil.copy2(entry, copy / entry.name)
    return copy / "ledger.db"


def _fixture(
    tmp_path: Path, reviewed: tuple[str, ...] = (READY_HEAD, LATER_HEAD)
) -> Fixture:
    """`reviewed`: the heads that hold a clean two-family pair in the store."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, content in (("gh", GH_SHIM), ("git", GIT_SHIM)):
        script = bin_dir / name
        script.write_text(content, encoding="utf-8")
        script.chmod(0o755)
    # The sleep shim records each wait and returns at once: the CI wait runs
    # its polls without real time passing.
    sleep = bin_dir / "sleep"
    sleep.write_text(
        '#!/bin/sh\nprintf \'%s\\n\' "$1" >> "$SLEEP_LOG"\nexit 0\n',
        encoding="utf-8",
    )
    sleep.chmod(0o755)

    scratch = tmp_path / "scratch"
    job = scratch / "READY"
    (job / "worktree").mkdir(parents=True)
    (job / "pr-number.txt").write_text("42\n", encoding="utf-8")
    (job / "pr-body.md").write_text(BODY, encoding="utf-8")
    (job / "decision-return.md").write_text(
        "## Decisions\nnone — no material decision this build\n", encoding="utf-8")
    local_head = tmp_path / "git-local-head"
    remote_head = tmp_path / "git-remote-head"
    local_head.write_text(READY_HEAD + "\n", encoding="utf-8")
    remote_head.write_text(READY_HEAD + "\n", encoding="utf-8")
    ready = tmp_path / "ready-state"
    pushed = tmp_path / "git-pushed"
    run_views = tmp_path / "gh-run-views"
    calls = tmp_path / "gh-calls"
    sleeps = tmp_path / "sleeps"
    lane_tmp = receipt_rig.mkdir_private(tmp_path / receipt_rig.LANE_TMP)
    script = _toolkit(tmp_path, "toolkit", SCRIPT.read_text(encoding="utf-8"))
    store = receipt_rig.Boundary.new_store(scratch / "receipts")
    for round_number, head in enumerate(reviewed, start=1):
        _claude_receipt(store, head, round_number)
        _sol_receipt(store, head, round_number)

    env = {
        key: value for key, value in os.environ.items()
        if key not in receipt_rig.TEMP_VARIABLES
    }
    env.update(
        TMPDIR=str(lane_tmp),
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        HOME=str(tmp_path / "home"),
        LC_ALL="C",
        LANG="C",
        LEDGER_DB=str(_default_ledger(tmp_path)),
        GH_BODY=BODY,
        GH_READY_STATE=str(ready),
        GH_RUN_VIEWS=str(run_views),
        GIT_LOCAL_HEAD_STATE=str(local_head),
        GIT_REMOTE_HEAD_STATE=str(remote_head),
        GIT_PUSHED_STATE=str(pushed),
        GH_CALL_LOG=str(calls),
        GH_FULL_VIEW_COUNT=str(tmp_path / "gh-full-view-count"),
        GH_RUNS_COUNT=str(tmp_path / "gh-runs-count"),
        GH_WORKFLOWS_COUNT=str(tmp_path / "gh-workflows-count"),
        GH_STATE_COUNT=str(tmp_path / "gh-state-count"),
        GH_IDENTITY_COUNT=str(tmp_path / "gh-identity-count"),
        SLEEP_LOG=str(sleeps),
        READY_AT=READY_AT,
        PUBLIC_OPTICS_PATTERNS=str(
            ROOT / "scripts" / "tests" / "fixtures" / "public-optics" / "patterns.tsv"
        ),
    )
    return Fixture(
        env,
        scratch,
        job,
        ready,
        pushed,
        local_head,
        remote_head,
        run_views,
        calls,
        sleeps,
        script,
        store,
    )


def _posted_review(fixture: Fixture) -> str:
    body = fixture.ready.with_suffix(".body")
    assert body.exists(), "no review block was posted"
    return body.read_text(encoding="utf-8")


def test_rendered_review_posts_without_seat_file(tmp_path: Path):
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    assert result.returncode == 0, result.stderr
    body = _posted_review(fixture)
    assert "## Review" in body, "receipt-derived review heading missing"
    assert "Round 1; lane claude-empirical; family claude; model claude-opus-5-5" in body
    assert "head aaaaaaaa; verdict approved; issues 0" in body
    assert "cccccccc" not in body, "another head's receipt reached the review"


def test_seat_review_file_is_ignored(tmp_path: Path):
    fixture = _fixture(tmp_path)
    (fixture.job / "review-block.md").write_text("DIRECTOR-11 seat narrative\n")
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    assert result.returncode == 0, result.stderr
    assert "seat narrative" not in _posted_review(fixture), "seat-written review was posted"
    assert result.stderr.count("review-block.md is ignored") == 1


RENDER_WITHHELD = "This note was withheld from the public text."

@pytest.mark.parametrize("text,reason", [
    ("Approved under DIRECTOR-11.", None),
    ("Hidden\x1b note.", "review_render_control_character: findings.description"),
])
def test_render_refuses_before_posting(tmp_path: Path, text: str, reason: str):
    fixture = _fixture(tmp_path, reviewed=())
    note = {"file": "scripts/example.py", "line": 12, "description": text,
            "cell": "nit", "cell_reason": "minor-note"}
    _claude_receipt(fixture.store, READY_HEAD, 1, findings=[note], severity_rubric="v2",
                    hardened_carried=[], cells={"block": 0, "harden": 0, "nit": 1})
    _sol_receipt(fixture.store, READY_HEAD, 1)
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    if reason is None:
        assert result.returncode == 0, result.stderr
        body = _posted_review(fixture)
        assert f"  - Minor scripts/example.py:12: {RENDER_WITHHELD}" in body
        assert text not in body, "withheld sentence reached a body edit"
        assert "DIRECTOR-11" not in body
        assert "DIRECTOR-11" not in result.stdout
        assert "DIRECTOR-11" not in result.stderr
        for call in _calls(fixture):
            assert text not in call, call
            assert "DIRECTOR-11" not in call, call
        assert fixture.ready.exists(), "withheld note did not flip"
    else:
        assert reason in result.stderr, "render refusal missing: " + result.stderr
        assert result.returncode != 0
        assert not any(call.startswith(("pr edit ", "pr ready ")) for call in _calls(fixture)), "refused render posted or flipped"


@pytest.mark.parametrize("text", [
    "session_abcdefghij", "/Users/alice_smith/", 'Alice said "keep this".',
])
def test_render_scans_display_values_before_escaping(tmp_path: Path, text: str):
    fixture = _fixture(tmp_path, reviewed=())
    note = {"file": "scripts/example.py", "line": 12, "description": text,
            "cell": "nit", "cell_reason": "minor-note"}
    _claude_receipt(fixture.store, READY_HEAD, 1, findings=[note], severity_rubric="v2",
                    hardened_carried=[], cells={"block": 0, "harden": 0, "nit": 1})
    _sol_receipt(fixture.store, READY_HEAD, 1)
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    assert result.returncode == 0, result.stderr
    body = _posted_review(fixture)
    assert f"  - Minor scripts/example.py:12: {RENDER_WITHHELD}" in body
    assert text not in body, "raw display value reached a body edit"
    assert text not in result.stdout
    assert text not in result.stderr
    for call in _calls(fixture):
        assert text not in call, call
    assert "Alice said" not in body
    assert "keep this" not in body
    assert "alice_smith" not in body
    assert "session_abcdefghij" not in body
    assert fixture.ready.exists(), "withheld note did not flip"


@pytest.mark.parametrize("line", [None, 12])
def test_render_scans_composed_quote_before_posting(tmp_path: Path, line):
    fixture = _fixture(tmp_path, reviewed=())
    note = {"file": "docs/Alice said", "line": line, "description": '"keep this" now.',
            "cell": "nit", "cell_reason": "minor-note"}
    _claude_receipt(
        fixture.store, READY_HEAD, 1, findings=[note], severity_rubric="v2",
        hardened_carried=[], cells={"block": 0, "harden": 0, "nit": 1},
    )
    _sol_receipt(fixture.store, READY_HEAD, 1)
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    if line is None:
        assert "review_render_public_optics: findings" in result.stderr, "composed quote escaped the optics scan: " + result.stderr
        assert result.returncode != 0
        assert not any(call.startswith(("pr edit ", "pr ready ")) for call in _calls(fixture)), "composed-line refusal posted or flipped"
        assert not fixture.ready.exists(), "composed-line refusal flipped READY"
    else:
        assert result.returncode == 0, result.stderr
        assert "Minor docs/Alice said:12: &quot;keep this&quot; now." in _posted_review(fixture)
        assert fixture.ready.exists(), "located note did not flip"


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried", "fixed_by_delta"])
@pytest.mark.parametrize("line", [None, 12])
def test_review_render_scans_composed_entry(tmp_path: Path, monkeypatch, entry_name: str, line):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    patterns = tmp_path / "optics.tsv"
    patterns.write_text(
        "pr\tinternals\t-\tdocs/\\[case\\](?::12)?: (Keep|probe-run)\tomit this composed display line\n"
    )
    monkeypatch.setenv("PUBLIC_OPTICS_PATTERNS", str(patterns))
    entry = {"file": "docs/[case]", "line": line, "description": "Keep this note.",
             "cell_reason": "minor-note", "settle": {"kind": "probe-run"}}
    with pytest.raises(reader.Refusal, match="review_render_public_optics: " + entry_name):
        reader.render_review([("claude", _render_doc(**{entry_name: [entry]}))])


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried"])
@pytest.mark.parametrize("line", [None, 12])
@pytest.mark.parametrize("description", ["Keep this note.", "See session_abcdefghij."])
def test_review_render_scans_raw_minor_locator(tmp_path, monkeypatch, entry_name, line, description):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    patterns = tmp_path / "optics.tsv"
    patterns.write_text(
        "pr\tinternals\t-\tdocs/\\[case\\](?::12)?: \tomit this composed display line\n"
    )
    monkeypatch.setenv("PUBLIC_OPTICS_PATTERNS", str(patterns))
    entry = {"file": "docs/[case]", "line": line, "description": description,
             "cell_reason": "minor-note"}
    directory = tmp_path / "render"
    directory.mkdir()
    with pytest.raises(
        reader.Refusal, match=r"review_render_public_optics: " + entry_name + "$",
    ):
        reader.write_review_render(
            str(directory), [("claude", _render_doc(**{entry_name: [entry]}))],
        )
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried"])
def test_review_render_withholds_private_minor_sentence(capsys, entry_name):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    token = "session_abcdefghij"
    entry = {"file": "src/a.py", "line": 3, "description": f"See {token} in the note.",
             "cell_reason": "minor-note"}
    rendered = reader.render_review([("claude", _render_doc(**{entry_name: [entry]}))])
    assert reader.MINOR_NOTE_PLACEHOLDER == RENDER_WITHHELD
    assert rendered.splitlines()[3:] == [f"  - Minor src/a.py:3: {RENDER_WITHHELD}"]
    assert token not in rendered
    captured = capsys.readouterr()
    assert captured.out == ""
    assert token not in captured.err
    assert captured.err == f"review_render_withheld: {entry_name} 1\n"


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried"])
def test_review_render_control_and_private_token_refuses(entry_name):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {"file": "src/a.py", "line": 3, "description": "See session_abcdefghij.\x1b",
             "cell_reason": "minor-note"}
    with pytest.raises(
        reader.Refusal,
        match="review_render_control_character: " + entry_name + ".description",
    ):
        reader.render_review([("claude", _render_doc(**{entry_name: [entry]}))])


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried"])
def test_review_render_minor_home_path_refuses(entry_name):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {"file": "/Users/alice_smith/x.py", "line": 12, "description": "See session_abcdefghij.",
             "cell_reason": "minor-note"}
    with pytest.raises(
        reader.Refusal, match=r"review_render_public_optics: " + entry_name + r"\.file$",
    ):
        reader.render_review([("claude", _render_doc(**{entry_name: [entry]}))])


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried"])
@pytest.mark.parametrize("location,reason", [
    ({"file": "src/\x1ba.py", "line": 3}, "review_render_control_character: {name}.file"),
    ({"file": "src/a.py", "line": 0}, "review_render_field_invalid: {name}.line"),
    ({"file": "src/a.py", "line": True}, "review_render_field_invalid: {name}.line"),
    ({"file": "src/a.py"}, "review_render_field_invalid: {name}.location"),
    ({"file": None, "line": 3}, "review_render_field_invalid: {name}.file"),
], ids=["control-file", "zero-line", "bool-line", "missing-line", "line-without-file"])
def test_review_render_withheld_location_refuses(tmp_path, entry_name, location, reason):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {**location, "description": "See session_abcdefghij.", "cell_reason": "minor-note"}
    directory = tmp_path / "render"
    directory.mkdir()
    with pytest.raises(
        reader.Refusal, match=re.escape(reason.format(name=entry_name)) + "$",
    ):
        reader.write_review_render(
            str(directory), [("claude", _render_doc(**{entry_name: [entry]}))],
        )
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried"])
def test_review_render_placeholder_second_scan_refuses(tmp_path, monkeypatch, entry_name):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    patterns = tmp_path / "optics.tsv"
    patterns.write_text(
        "pr\tinternals\t-\t%s\tplaceholder must not post\n" % re.escape(reader.MINOR_NOTE_PLACEHOLDER)
    )
    monkeypatch.setenv("PUBLIC_OPTICS_PATTERNS", str(patterns))
    entry = {"file": "src/a.py", "line": 3, "description": "See session_abcdefghij.",
             "cell_reason": "minor-note"}
    directory = tmp_path / "render"
    directory.mkdir()
    with pytest.raises(reader.Refusal, match=r"review_render_public_optics: " + entry_name + "$"):
        reader.write_review_render(
            str(directory), [("claude", _render_doc(**{entry_name: [entry]}))],
        )
    assert list(directory.iterdir()) == []


def test_render_file_only_locations(tmp_path: Path):
    fixture = _fixture(tmp_path, reviewed=())
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    note = {"file": "src/example.py", "line": None, "description": "Keep this note.",
            "cell": "nit", "cell_reason": "minor-note"}
    # A group-member settlement is the certified path for a file-only fixed
    # block: standalone settlements require a complete locator.
    tag = "[reach: user (ordinary flow); breaks: avail; evidence: probed]"
    parent = {"file": "src/parent.py", "line": 9, "description": "The grouped cases:",
              "cell": "block", "cell_reason": "untagged"}
    member = {"file": "src/example.py", "line": None,
              "description": "The grouped case. " + tag,
              "cell": "block", "cell_reason": "unlocated", "reach": "user",
              "breaks": "avail", "evidence": "probed"}
    raw = "- `src/parent.py:9` — The grouped cases:\n  - The grouped case.\n  " + tag + "\n"
    digest = hashlib.sha256(raw.encode()).hexdigest()
    _claude_receipt(fixture.store, LATER_HEAD, 1, findings=[parent, member],
                    severity_rubric="v2", hardened_carried=[], open_bugs=2,
                    cells={"block": 2, "harden": 0, "nit": 0}, result_sha256=digest)
    carried = [{**entry, "residual_root": reader.carried_id(entry), "raised_round": 1}
               for entry in (parent, member)]
    source = _claude_receipt(
        fixture.store, READY_HEAD, 2, findings=[note], severity_rubric="v2",
        hardened_carried=[], nits_carried=[{**note, "repeats": 1}],
        blocks_carried=carried, open_bugs=2, cells={"block": 2, "harden": 0, "nit": 1},
        reconcile_base=LATER_HEAD, reconcile_diff_sha256="b" * 64, blind_violated=[],
    )
    root = reader.carried_id(parent)
    sibling = fixture.store / "pr-42-claude-empirical-r2-settled" / "review-run.json"
    sibling.parent.mkdir()
    archive = reader.settle_group_output(sibling.parent.name, root)
    (fixture.store / archive).write_text(raw)
    settle = {
        "kind": "probe-run", "prior": root, "root": root, "raised_head": LATER_HEAD,
        "touched_hunks": [[[9, 1], [9, 1]]],
        "group": {"raw_path": archive, "raw_sha256": digest},
        "probe": {
            "selector": "test:scripts/tests/test_example.py::test_group", "method": "reverse-apply",
            "unfixed_tree": "d" * 40, "head_tree": "e" * 40,
            "red": {"exit": 1, "output_sha256": "3" * 64},
            "green": {"exit": 0, "output_sha256": "4" * 64},
        },
    }
    doc = json.loads(source.read_bytes())
    doc.update(
        blocks_carried=[], open_bugs=0, cells={"block": 0, "harden": 0, "nit": 1},
        fixed_by_delta=[
            {**carried[0], "settle": settle},
            {**carried[1], "settle": {"kind": "group-member", "parent": root, "root": root}},
        ],
        settled_from={"receipt": str(source.relative_to(fixture.store)),
                      "sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
        settled_by="fixture", settled_at="2026-11-07T12:00:00Z",
        settle_reason="The grouped cases passed the recorded probe.",
    )
    data = json.dumps(doc).encode()
    sibling.write_bytes(data)
    with (fixture.store / "review-run.index").open("a") as index:
        index.write(receipt_rig.index_line(fixture.store, sibling, data))
    _sol_receipt(fixture.store, READY_HEAD, 2)
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    assert result.returncode == 0, "file-only receipt refused: " + result.stderr
    body = _posted_review(fixture)
    assert body.count("Minor src/example.py: Keep this note.") == 2
    assert "Settled block src/example.py: group-member." in body
    assert fixture.ready.exists(), "file-only receipt did not flip"


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried", "fixed_by_delta"])
@pytest.mark.parametrize("file,line", [
    (None, 12), ("src/example.py", 0), ("src/example.py", -1),
    ("src/example.py", True), ("src/example.py", "12"), ("src/example.py", 1.5),
])
def test_review_render_location_grammar(entry_name: str, file, line):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {"file": file, "line": line, "description": "Keep this note.",
             "cell_reason": "minor-note", "settle": {"kind": "probe-run"}}
    field = ".file" if file is None else ".line"
    with pytest.raises(reader.Refusal, match="review_render_field_invalid: " + entry_name + field):
        reader.render_review([("claude", _render_doc(**{entry_name: [entry]}))])


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried"])
def test_review_render_minor_non_repo_paths(entry_name):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entries = [
        {"file": file, "line": line, "description": "Keep this note.",
         "cell_reason": "minor-note"}
        for file, line in [
            ("/dev/null", None), ("/etc/hosts", 12), ("/tmp/[note]<tag>&", 3),
        ]
    ]
    rendered = reader.render_review([("claude", _render_doc(**{entry_name: entries}))])
    assert rendered.splitlines()[3:] == [
        "  - Minor /dev/null: Keep this note.",
        "  - Minor /etc/hosts:12: Keep this note.",
        r"  - Minor /tmp/\[note\]&lt;tag&gt;&amp;:3: Keep this note.",
    ]


def test_review_render_minor_carried_live_receipt_paths():
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entries = [
        {"file": "/dev/null", "line": None, "severity": "info",
         "cell_reason": "minor-note", "description": "Keep this informational note."},
        {"file": "skills/../core", "line": None, "severity": "info",
         "cell_reason": "minor-note", "description": "Keep this relative-path note."},
    ]
    rendered = reader.render_review([("claude", _render_doc(nits_carried=entries))])
    assert rendered.splitlines()[3:] == [
        "  - Minor /dev/null: Keep this informational note.",
        "  - Minor skills/../core: Keep this relative-path note.",
    ]


@pytest.mark.parametrize("file", ["/dev/null", "/etc/hosts"])
def test_review_render_settled_non_repo_path_refuses(file):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {"file": file, "line": 12, "settle": {"kind": "probe-run"}}
    with pytest.raises(reader.Refusal, match="review_render_field_invalid: fixed_by_delta.file"):
        reader.render_review([("claude", _render_doc(fixed_by_delta=[entry]))])


def test_review_render_settled_dot_dot_path_refuses():
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {"file": "skills/../core", "line": None, "severity": "info",
             "cell_reason": "minor-note", "settle": {"kind": "probe-run"}}
    with pytest.raises(reader.Refusal, match="review_render_field_invalid: fixed_by_delta.file"):
        reader.render_review([("claude", _render_doc(fixed_by_delta=[entry]))])


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried"])
def test_review_render_minor_non_repo_control_refuses(entry_name):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {"file": "/etc/ho\x1bsts", "line": None, "description": "Keep this note.",
             "cell_reason": "minor-note"}
    with pytest.raises(reader.Refusal, match="review_render_control_character: " + entry_name + ".file"):
        reader.render_review([("claude", _render_doc(**{entry_name: [entry]}))])


def test_render_sol_refusal_line_posts_once(tmp_path: Path):
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 1)
    sol_path = _sol_receipt(
        fixture.store, READY_HEAD, 1, served_model=None, verdict="crashed",
        open_bugs=None, result_path=None,
        failure={"reason": "review_run_sol_refused_twice: code=cyber_policy", "exit_code": 1,
                 "log_path": "/s/l", "raw_output_path": "/s/e2"},
        refusal={"schema": "sol-refusal/v1", "code": "cyber_policy", "attempts": [
            {"brief": "original", "brief_path": "/s/b1", "brief_sha256": "1" * 64,
             "events_path": "/s/e1", "events_sha256": "2" * 64},
            {"brief": "rephrased", "brief_path": "/s/b2", "brief_sha256": "3" * 64,
             "events_path": "/s/e2", "events_sha256": "4" * 64},
        ]},
    )
    # Serve edits back to the existing visible-line check, as GitHub does.
    gh = tmp_path / "bin" / "gh"
    gh.write_text(gh.read_text().replace(
        'os.environ["GH_BODY"]',
        '(ready.with_suffix(".body").read_text() if ready.with_suffix(".body").exists() else os.environ["GH_BODY"])',
    ))
    patterns = tmp_path / "optics.tsv"
    patterns.write_text("\n".join(
        row for row in Path(fixture.env["PUBLIC_OPTICS_PATTERNS"]).read_text().splitlines()
        if "])Sol([" not in row
    ) + "\n")
    fixture.env["PUBLIC_OPTICS_PATTERNS"] = str(patterns)
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    assert result.returncode == 0, result.stderr
    body = _posted_review(fixture)
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    line = reader.sol_refused_line([(str(sol_path), json.loads(sol_path.read_text()))], READY_HEAD)
    assert body.count(line) == 1, "Sol-refusal line was posted more than once"
    assert line in reader.visible_lines(body), "merge gate cannot see the Sol-refusal line"
    assert "## Review" in body
    assert fixture.ready.exists(), "Sol-refusal pair did not flip"


def test_render_sol_refusal_optics_before_body_edit(tmp_path: Path):
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 1)
    sol_path = _sol_receipt(
        fixture.store, READY_HEAD, 1, served_model=None, verdict="crashed",
        open_bugs=None, result_path=None,
        failure={"reason": "review_run_sol_refused_twice: code=cyber_policy", "exit_code": 1,
                 "log_path": "/s/l", "raw_output_path": "/s/e2"},
        refusal={"schema": "sol-refusal/v1", "code": "cyber_policy", "attempts": [
            {"brief": "original", "brief_path": "/s/b1", "brief_sha256": "1" * 64,
             "events_path": "/s/e1", "events_sha256": "2" * 64},
            {"brief": "rephrased", "brief_path": "/s/b2", "brief_sha256": "3" * 64,
             "events_path": "/s/e2", "events_sha256": "4" * 64},
        ]},
    )
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    line = reader.sol_refused_line([(str(sol_path), json.loads(sol_path.read_text()))], READY_HEAD)
    patterns = tmp_path / "optics.tsv"
    patterns.write_text("pr\tinternals\t-\t" + re.escape(line) + "\tomit this refusal line\n")
    fixture.env["PUBLIC_OPTICS_PATTERNS"] = str(patterns)
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    assert "review_render_public_optics: sol_refusal" in result.stderr, "Sol-refusal line escaped the pre-edit optics scan: " + result.stderr
    assert result.returncode != 0
    assert not any(call.startswith(("pr edit ", "pr ready ")) for call in _calls(fixture)), "Sol-refusal optics hit posted or flipped"
    assert not fixture.ready.exists(), "Sol-refusal optics hit flipped READY"


@pytest.mark.parametrize("change,field", [
    ({"tier": "Guard"}, "tier"), ({"round": 0}, "round"), ({"tier": None}, "tier"),
])
def test_render_metadata_refuses_before_posting(tmp_path, change, field):
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 1, **change)
    _sol_receipt(fixture.store, READY_HEAD, 1)
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    assert "review_render_field_invalid: " + field in result.stderr
    assert not any(call.startswith(("pr edit ", "pr ready ")) for call in _calls(fixture)), "invalid metadata posted or flipped"


def _render_doc(**changes):
    doc = {"tier": "guard", "round": 1, "lane": "claude-empirical",
           "served_model": "claude-opus-5-5", "reviewed_head": READY_HEAD,
           "verdict": "approved", "open_bugs": 0}
    doc.update(changes)
    return doc


def test_review_render_is_deterministic_and_lists_notes_and_settlements():
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    doc = _render_doc(
        findings=[{"cell_reason": "minor-note", "file": "src/a.py", "line": 9,
                   "description": "Keep <literal> [text]. Omit this sentence."}],
        fixed_by_delta=[{"file": "src/b.py", "line": 5, "settle": {"kind": "probe-run"}}],
    )
    sol = _render_doc(lane="sol", served_model="gpt-5.6-sol")
    rendered = reader.render_review([("gpt", sol), ("claude", doc)])
    assert rendered == reader.render_review([("claude", doc), ("gpt", sol)]), "receipt order changed rendered bytes"
    assert "Minor src/a.py:9: Keep &lt;literal&gt; \\[text\\]." in rendered
    assert "Omit this sentence" not in rendered
    assert "Settled block src/b.py:5: probe-run." in rendered



@pytest.mark.parametrize("entry_name", ["findings", "nits_carried"])
@pytest.mark.parametrize("note,expected", [
    ("Keep `(Fable bar on JH2, finding H-d)` and `(<repo>#<PR> r<round>)`.",
     "Keep `(Fable bar on JH2, finding H-d)` and `(<repo>#<PR> r<round>)`."),
    ("Keep ``a `backtick` and <tag>``.",
     "Keep ``a `backtick` and <tag>``."),
    ("[link](target) `<tag> (value)` # heading",
     r"\[link\]\(target\) `<tag> (value)` \# heading"),
])
def test_review_render_preserves_code_spans(entry_name, note, expected):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {"cell_reason": "minor-note", "file": None, "line": None,
             "description": note}
    rendered = reader.render_review([("claude", _render_doc(**{entry_name: [entry]}))])
    assert f"  - Minor unlocated: {expected}\n" in rendered, "code-span contents were escaped"


@pytest.mark.parametrize("note,expected", [
    ("Keep `unbalanced <tag> (value)", "``Keep `unbalanced <tag> (value)``"),
    ("`<tag> [link](target)", "`` `<tag> [link](target) ``"),
    ("Keep ```unbalanced`", "```` Keep ```unbalanced` ````"),
    (" `unbalanced ", "``  `unbalanced  ``"),
    ("Keep `<tag>` then `unbalanced", "``Keep `<tag>` then `unbalanced``"),
])
def test_review_render_unbalanced_backticks_are_code_safe(note, expected):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {"cell_reason": "minor-note", "file": None, "line": None,
             "description": note}
    rendered = reader.render_review([("claude", _render_doc(findings=[entry]))])
    assert f"  - Minor unlocated: {expected}\n" in rendered, "unmatched backticks lacked a safe delimiter"


@pytest.mark.parametrize("entry_name", ["findings", "nits_carried"])
@pytest.mark.parametrize("note,expected", [
    pytest.param(
        'The reviewer\'s note isn\'t "safe".',
        "The reviewer&#x27;s note isn&#x27;t &quot;safe&quot;.",
        id="apostrophes_and_quotes",
    ),
    pytest.param(
        "Keep &#x27; and &# heading as written.",
        r"Keep &amp;\#x27; and &amp;\# heading as written.",
        id="ampersand_number_sign",
    ),
])
def test_review_render_preserves_prose_entities(entry_name, note, expected):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {"cell_reason": "minor-note", "file": None, "line": None,
             "description": note}
    rendered = reader.render_review([("claude", _render_doc(**{entry_name: [entry]}))])
    assert rendered.splitlines()[3:] == [f"  - Minor unlocated: {expected}"]


@pytest.mark.parametrize("note,expected", [
    ("# heading", r"\# heading"),
    ("| table |", r"\| table \|"),
    ("<!-- hidden --> [link](target) & <tag>",
     r"&lt;!-- hidden --&gt; \[link\]\(target\) &amp; &lt;tag&gt;"),
    ("*emphasis* + ~strike~ ![image](target)",
     r"\*emphasis\* \+ \~strike\~ \!\[image\]\(target\)"),
])
def test_review_render_escapes_note_structure(note, expected):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    entry = {"cell_reason": "minor-note", "file": None, "line": None,
             "description": note}
    rendered = reader.render_review([("claude", _render_doc(findings=[entry]))])
    assert rendered.splitlines()[3:] == [f"  - Minor unlocated: {expected}"], "note markup was not escaped exactly once"


@pytest.mark.parametrize("field,value", [
    ("tier", None), ("tier", "Guard"), ("tier", " guard"), ("tier", "guard "),
    ("round", 0), ("round", True), ("round", "1"), ("round", 1.0),
    ("lane", "Sol"), ("lane", "sol "), ("served_model", "claude-opus-5-5\n"),
    ("served_model", "claude-" + "a" * 128), ("reviewed_head", "A" * 40),
    ("verdict", "APPROVE"), ("open_bugs", -1), ("open_bugs", True),
])
def test_review_render_rejects_metadata_grammar(field, value):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    with pytest.raises(reader.Refusal, match="review_render_.*: " + field):
        reader.render_review([("claude", _render_doc(**{field: value}))])


@pytest.mark.parametrize("field", [
    "tier", "round", "lane", "served_model", "reviewed_head", "verdict", "open_bugs",
])
def test_review_render_rejects_missing_metadata(field):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    doc = _render_doc()
    del doc[field]
    with pytest.raises(reader.Refusal, match="review_render_field_invalid: " + field):
        reader.render_review([("claude", doc)])


def test_review_render_exclusive_write_keeps_prior_output(tmp_path):
    reader = _load(receipt_rig.SOURCE / "review_receipts.py", "render_reader")
    reader.write_review_render(str(tmp_path), [("claude", _render_doc())])
    before = (tmp_path / "review.md").read_bytes()
    with pytest.raises(reader.Refusal, match="review_render_unwritable"):
        reader.write_review_render(str(tmp_path), [("claude", _render_doc(round=2))])
    assert (tmp_path / "review.md").read_bytes() == before, "second writer replaced the first render"


def _move_head(fixture: Fixture, head: str) -> None:
    """Move the PR head as a push does."""
    fixture.remote_head.write_text(head + "\n", encoding="utf-8")


def _calls(fixture: Fixture) -> list[str]:
    """Every gh call roll-land made, in order."""
    if not fixture.calls.exists():
        return []
    return fixture.calls.read_text(encoding="utf-8").splitlines()


def _sleeps(fixture: Fixture) -> list[str]:
    """Every sleep roll-land asked for, in seconds, in order."""
    if not fixture.sleeps.exists():
        return []
    return fixture.sleeps.read_text(encoding="utf-8").splitlines()


def _runs_reads(fixture: Fixture) -> int:
    """How many times the runs on a head were read: once per verdict call.

    Each poll of the wait makes one verdict call, and a run that gets to
    certification makes one more after its final head read.
    """
    return len([call for call in _calls(fixture) if "/actions/runs?head_sha=" in call])


def _in_progress(run_id: int, head: str, **fields: object) -> dict[str, object]:
    run = _run(run_id, head, **fields)
    run["status"] = "in_progress"
    return run


def _tamper_baseline(fixture: Fixture, recorded: dict[str, str]) -> None:
    """Rewrite the READY baseline after the flip writes it and before CI is
    certified."""
    fixture.env.update(
        TAMPER_BASELINE_PATH=str(fixture.job / "ready-baseline.json"),
        TAMPER_BASELINE_JSON=json.dumps(recorded),
    )


def _invoke(
    fixture: Fixture,
    runs: list[dict[str, object]],
    *,
    remote_head_after_ready: str | None = None,
    workflows: list[dict[str, object]] | None = None,
    run_jobs: dict[int, list[dict[str, object]]] | None = None,
    head_files: dict[str, list[str]] | None = None,
    extra_args: list[str] | None = None,
    merge_state: str = "CLEAN",
    script: Path | None = None,
    ci_wait_min: int | None = 1,
    timeout: float = 20,
) -> subprocess.CompletedProcess[str]:
    # The CI wait bound defaults to 1 minute here (two 30-second waits, which
    # the sleep shim skips), so a test whose CI never finishes ends at once.
    # None passes no --ci-wait-min, for the 60-minute default. The timeout
    # fails a wait that never ends instead of hanging the suite.
    current_head = remote_head_after_ready or fixture.remote_head.read_text(
        encoding="utf-8"
    ).strip()
    env = fixture.env.copy()
    env.update(
        GH_RUNS=json.dumps(runs),
        GH_MERGE_STATE=merge_state,
        GH_WORKFLOWS=json.dumps(workflows if workflows is not None else [CI_WORKFLOW]),
        GH_RUN_JOBS=json.dumps(
            {str(run_id): jobs for run_id, jobs in (run_jobs or {}).items()}
        ),
        GIT_HEAD_FILES=json.dumps(
            head_files if head_files is not None else {current_head: [CI_PATH]}
        ),
    )
    env["ROLL_LAND_HEAD_FILES"] = env["GIT_HEAD_FILES"]
    if remote_head_after_ready is not None:
        env["REMOTE_HEAD_AFTER_READY"] = remote_head_after_ready
    wait_args = [] if ci_wait_min is None else ["--ci-wait-min", str(ci_wait_min)]
    try:
        return _bash_run(
            [
                "bash",
                str(script or fixture.script),
                *wait_args,
                *(extra_args or []),
                "--scratch",
                str(fixture.scratch),
                "--repo",
                "owner/repo",
                "READY",
            ],
            env,
            fixture.scratch.parent,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        pytest.fail(
            f"roll-land did not finish within {timeout} s; the CI wait never "
            f"ended: polls={_runs_reads(fixture)}, "
            f"stderr tail={str(error.stderr)[-300:]!r}"
        )


def _script_after_verification(tmp_path: Path, injected: str) -> Path:
    """Copy roll-land.sh with ``injected`` run right after the retirement
    identity check, as a racer acting once the quarantine is verified."""
    source = SCRIPT.read_text(encoding="utf-8")
    assert source.count(VERIFIED) == 1
    return _toolkit(
        tmp_path, "race-toolkit", source.replace(VERIFIED, VERIFIED + injected)
    )


def _race(
    tmp_path: Path,
    mode: str,
    *,
    prior_baseline: bool = True,
    extra_env: dict[str, str] | None = None,
) -> tuple[Fixture, Path, subprocess.CompletedProcess[str], list[str]]:
    fixture = _fixture(tmp_path)
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(RACE_SITECUSTOMIZE, encoding="utf-8")
    log = tmp_path / "race.log"
    fixture.env.update(
        PYTHONPATH=str(site),
        ROLL_LAND_RACE_MODE=mode,
        ROLL_LAND_RACE_LOG=str(log),
        ROLL_LAND_RACE_DIR=str(fixture.job),
    )
    if extra_env:
        fixture.env.update(extra_env)
    baseline = fixture.job / "ready-baseline.json"
    if prior_baseline:
        baseline.write_text(ORIGINAL_BASELINE, encoding="utf-8")
    result = _invoke(fixture, [_run(701, READY_HEAD)])
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return fixture, baseline, result, lines


def _assert_refused_before_ready(
    fixture: Fixture, result: subprocess.CompletedProcess[str]
) -> None:
    assert result.returncode == 7, (
        f"retirement was not refused: rc={result.returncode}, "
        f"stdout={result.stdout!r}, stderr={result.stderr!r}"
    )
    assert not fixture.ready.exists(), "refusal happened after READY"
    assert not fixture.pushed.exists(), "refusal happened after push"
    assert "MERGE-ASK:" not in result.stdout
    assert UMBRELLA in result.stderr


def _raced_path(fixture: Fixture, lines: list[str], kind: str) -> Path:
    names = [line.split(" ", 1)[1] for line in lines if line.startswith(kind + " ")]
    assert len(names) == 1, f"race hook did not fire exactly once: {lines}"
    return fixture.job / names[0]


def _missing(head: str) -> str:
    """The verdict's reason when there is no bound run on `head`, and none explains why."""
    return f"no workflow run on {head}"


def test_ready_flip_pushes_no_commit_and_names_the_reviewed_head(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    before = fixture.remote_head.read_text(encoding="utf-8").strip()
    result = _invoke(fixture, [_run(601, READY_HEAD)])

    assert result.returncode == 0, result.stdout + result.stderr
    assert fixture.ready.exists(), "the PR was never marked ready"
    assert not fixture.pushed.exists(), (
        "the READY flip pushed a commit: "
        f"{fixture.pushed.read_text(encoding='utf-8').strip()}"
    )
    after = fixture.remote_head.read_text(encoding="utf-8").strip()
    assert before == after == READY_HEAD, (before, after)
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=601 (CI)" in result.stdout
    recorded = json.loads((fixture.job / "ready-baseline.json").read_text())
    assert recorded == {"ready_head": READY_HEAD}
    assert not [call for call in _calls(fixture) if "/activity" in call], (
        "the flip read the repository activity feed"
    )


def test_run_created_before_ready_certifies(tmp_path: Path) -> None:
    # A1 (owner decision 2026-11-23): a green full run from the draft cycle on
    # the same head certifies it, whenever it was created.
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [_run(101, READY_HEAD, created_at=BEFORE_READY_AT)])

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=101 (CI)" in result.stdout
    assert STILL_PENDING.format(head=READY_HEAD, minutes=1) not in result.stderr


def _rerun_fixture(tmp_path: Path) -> Fixture:
    # The PR is already ready when roll-land starts: a rerun, which never
    # certifies.
    fixture = _fixture(tmp_path)
    fixture.ready.write_text("ready\n", encoding="utf-8")
    return fixture


def test_run_created_at_the_ready_time_counts(tmp_path: Path) -> None:
    # A1: merge-pr counts a run whenever it was created, the READY second included.
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [_run(103, READY_HEAD, created_at=READY_AT)])

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"head={READY_HEAD} run=103 (CI)" in result.stdout


def test_run_after_the_ready_event_second_counts_beside_a_same_second_run(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [
        _run(104, READY_HEAD, created_at=READY_AT),
        _run(105, READY_HEAD, created_at="2026-10-10T13:00:01Z"),
    ])

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"head={READY_HEAD} run=105 (CI)" in result.stdout


def test_certification_never_reads_a_head_from_the_baseline(
    tmp_path: Path,
) -> None:
    # The baseline is display-only. Rewritten after the flip to name another
    # head whose post-READY CI is green, it certifies nothing: the flipped
    # head has no run of its own.
    fixture = _fixture(tmp_path)
    _tamper_baseline(fixture, {"ready_head": LATER_HEAD})
    result = _invoke(
        fixture,
        [_run(111, LATER_HEAD)],
        head_files={READY_HEAD: [CI_PATH], LATER_HEAD: [CI_PATH]},
    )

    assert result.returncode == 7, (
        "a tampered baseline head let another head's CI certify the PR: "
        f"rc={result.returncode}, stdout={result.stdout!r}"
    )
    assert _missing(READY_HEAD) in result.stderr
    assert "MERGE-ASK:" not in result.stdout
    assert json.loads((fixture.job / "ready-baseline.json").read_text()) == {
        "ready_head": LATER_HEAD
    }, "the baseline was not rewritten before certification"


def test_head_change_during_certification_is_refused(tmp_path: Path) -> None:
    # A push lands while CI is being certified: the head read again just
    # before the MERGE-ASK differs, so nothing is certified.
    fixture = _fixture(tmp_path)
    fixture.env["REMOTE_HEAD_AFTER_JOBS_READ"] = LATER_HEAD
    result = _invoke(fixture, [_run(512, READY_HEAD)])

    assert result.returncode == 7, (
        "a head pushed during certification still got a MERGE-ASK: "
        f"rc={result.returncode}, stdout={result.stdout!r}"
    )
    assert (
        f"roll-land: PR head changed during CI certification (was {READY_HEAD}, "
        f"now {LATER_HEAD}); nothing is certified"
    ) in result.stderr
    assert NOT_CERTIFIED in result.stderr
    assert "MERGE-ASK:" not in result.stdout


def test_unreadable_final_head_read_is_refused(tmp_path: Path) -> None:
    # The head read just before the MERGE-ASK fails. The head is then
    # unreadable, never assumed unchanged.
    fixture = _fixture(tmp_path)
    fixture.env["GH_FULL_VIEW_FAIL_AT"] = "2"
    result = _invoke(fixture, [_run(513, READY_HEAD)])

    assert result.returncode == 7, (
        "a failed final head read still got a MERGE-ASK: "
        f"rc={result.returncode}, stdout={result.stdout!r}"
    )
    assert (
        f"roll-land: PR head changed during CI certification (was {READY_HEAD}, "
        "now unreadable); nothing is certified"
    ) in result.stderr
    assert "MERGE-ASK:" not in result.stdout
    count = Path(fixture.env["GH_FULL_VIEW_COUNT"]).read_text(encoding="utf-8")
    assert count == "2", f"the failed read was not the final head read: {count}"


@pytest.mark.parametrize(
    "later_head_ci", [False, True], ids=["flipped-head-ci-only", "both-heads-ci"]
)
def test_push_between_the_flip_read_back_and_the_ci_head_read_is_refused(
    tmp_path: Path, later_head_ci: bool
) -> None:
    # LATER_HEAD lands after the post-flip read-back and before the head read
    # CI is certified on. CI is selected on the head the MERGE-ASK would name,
    # and that head must be the head this run flipped ready, so nothing is
    # certified: not when only the flipped head has green CI after READY, and
    # not when the pushed head has green CI of its own.
    fixture = _fixture(tmp_path)
    fixture.env["REMOTE_HEAD_AFTER_READ_BACK"] = LATER_HEAD
    runs = [_run(521, READY_HEAD)]
    if later_head_ci:
        runs.append(_run(522, LATER_HEAD))
    result = _invoke(
        fixture,
        runs,
        head_files={READY_HEAD: [CI_PATH], LATER_HEAD: [CI_PATH]},
    )

    assert result.returncode == 7, (
        "a head pushed after the flip was certified: "
        f"rc={result.returncode}, stdout={result.stdout!r}"
    )
    assert "MERGE-ASK:" not in result.stdout
    assert (
        f"roll_land_head_changed_after_ready: PR head {LATER_HEAD} is not the "
        f"head this run flipped ready ({READY_HEAD}); nothing is certified"
    ) in result.stderr
    assert NOT_CERTIFIED in result.stderr


@pytest.mark.parametrize(
    "case",
    ["same-head-ci-green", "head-pushed-after-ready-ci-green", "ci-pending"],
)
def test_rerun_of_an_already_ready_pr_is_refused_by_name(
    tmp_path: Path, case: str
) -> None:
    # roll-land starts on a PR that is already ready: an earlier run flipped
    # it. Nothing binds that READY event to the head the PR held then (the
    # branch may have gone C, then A, then READY, then C again), so the rerun
    # never certifies, whatever its CI says and whether or not the head moved.
    # It refuses before it flips, retires a baseline, pushes or reads CI.
    fixture = _rerun_fixture(tmp_path)
    baseline = fixture.job / "ready-baseline.json"
    recorded = json.dumps({"ready_head": READY_HEAD})
    baseline.write_text(recorded, encoding="utf-8")
    head = READY_HEAD
    if case == "head-pushed-after-ready-ci-green":
        head = LATER_HEAD
        _move_head(fixture, LATER_HEAD)
        fixture.local_head.write_text(LATER_HEAD + "\n", encoding="utf-8")
    run = _run(503, head)
    if case == "ci-pending":
        run["status"] = "in_progress"
    result = _invoke(
        fixture,
        [run],
        head_files={READY_HEAD: [CI_PATH], LATER_HEAD: [CI_PATH]},
    )

    assert result.returncode == 7, (
        "a rerun certified an already-ready PR it never flipped: "
        f"rc={result.returncode}, stdout={result.stdout!r}"
    )
    assert "MERGE-ASK:" not in result.stdout
    assert RERUN_REFUSAL in result.stderr
    calls = _calls(fixture)
    assert not [call for call in calls if call.startswith("pr ready")], calls
    assert not [call for call in calls if "actions/runs" in call], calls
    assert not fixture.pushed.exists(), "a commit was pushed for an already-ready PR"
    assert baseline.read_text(encoding="utf-8") == recorded
    assert not list(fixture.job.glob(QUARANTINE_GLOB))


def test_flip_run_with_ci_pending_is_not_certified_and_only_a_reflip_certifies(
    tmp_path: Path,
) -> None:
    # The flip run's wait ends while CI on the flipped head is still running:
    # nothing is certified and the fix is named. A rerun once that CI is green
    # is refused, because only the run that flips the PR ready certifies.
    # After gh pr ready --undo, a new flip whose post-READY run is green
    # certifies.
    fixture = _fixture(tmp_path)
    flip = _invoke(fixture, [_in_progress(541, READY_HEAD)])

    assert flip.returncode == 7, (
        "a flip run certified CI that was still pending: "
        f"rc={flip.returncode}, stdout={flip.stdout!r}"
    )
    assert "MERGE-ASK:" not in flip.stdout
    assert "roll-land: run 541 (CI) status=in_progress conclusion=None" in (
        flip.stderr.splitlines()
    )
    assert STILL_PENDING.format(head=READY_HEAD, minutes=1) in flip.stderr
    assert NOT_CERTIFIED in flip.stderr

    rerun = _invoke(fixture, [_run(541, READY_HEAD)])
    assert rerun.returncode == 7, (
        "a rerun certified CI that finished after the flip run ended: "
        f"rc={rerun.returncode}, stdout={rerun.stdout!r}"
    )
    assert RERUN_REFUSAL in rerun.stderr
    assert "MERGE-ASK:" not in rerun.stdout

    # gh pr ready --undo, then a new READY flip.
    fixture.ready.unlink()
    fixture.env["READY_AT"] = SECOND_READY_AT
    reflip = _invoke(
        fixture,
        [
            _run(541, READY_HEAD),
            _run(542, READY_HEAD, created_at="2026-10-11T14:00:01Z"),
        ],
    )
    assert reflip.returncode == 0, reflip.stdout + reflip.stderr
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=542 (CI)" in reflip.stdout


def test_flip_run_waits_for_ci_and_certifies_once_it_finishes(
    tmp_path: Path,
) -> None:
    # The flip starts the post-READY run. It has not appeared on the first
    # polls, then runs for longer than the eight quick tries a refusal gets,
    # then finishes green. The flip run waits through all of it, 30 seconds
    # between polls, inside its 10-minute bound, and certifies that run.
    fixture = _fixture(tmp_path)
    steps = (
        [[]] * 3
        + [[_in_progress(561, READY_HEAD)]] * 7
        + [[_run(561, READY_HEAD)]]
    )
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps(steps)
    result = _invoke(fixture, [], ci_wait_min=10)

    assert result.returncode == 0, (
        "the flip run did not wait for CI that finished inside the bound: "
        f"rc={result.returncode}, stderr={result.stderr!r}"
    )
    assert (
        f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=561 (CI)" in result.stdout
    )
    assert _sleeps(fixture) == ["30"] * 10, _sleeps(fixture)
    # Eleven polls, then the final verdict call.
    assert _runs_reads(fixture) == 12
    assert "not certified" not in result.stderr

def test_final_pending_run_waits_then_certifies(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    old = _run(551, READY_HEAD, created_at=BEFORE_READY_AT)
    queued = dict(_run(552, READY_HEAD), status="queued")
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps([
        [old], [old, queued], [old, _run(552, READY_HEAD)],
        [old, _run(553, READY_HEAD, created_at="2026-10-10T14:00:02Z")],
    ])
    result = _invoke(fixture, [])

    assert result.returncode == 0, "final pending verdict refused instead of waiting: " + result.stderr
    assert _sleeps(fixture) == ["30"]
    assert _runs_reads(fixture) == 4
    assert f"head={READY_HEAD} run=553 (CI)" in result.stdout
    assert "run=551 (CI)" not in result.stdout
    assert "run=552 (CI)" not in result.stdout


def test_final_pending_run_exhausts_shared_wait_budget(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    old = _run(551, READY_HEAD, created_at=BEFORE_READY_AT)
    queued = dict(_run(552, READY_HEAD), status="queued")
    # One wait is already spent before the final verdict first sees queued CI.
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps([
        [], [old], [old, queued],
    ])
    result = _invoke(fixture, [])

    assert _sleeps(fixture) == ["30", "30"], "final pending verdict did not use the remaining wait budget"
    _not_certified_by(result, "roll-land: run 552 (CI) status=queued conclusion=None")
    assert STILL_PENDING.format(head=READY_HEAD, minutes=1) in result.stderr
    assert _runs_reads(fixture) == 4


def test_final_pending_run_does_not_resume_after_poll_spends_wait_budget(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    old = _run(551, READY_HEAD, created_at=BEFORE_READY_AT)
    queued = dict(_run(552, READY_HEAD), status="queued")
    # Both waits are spent polling before the final verdict sees queued CI.
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps([
        [], [], [old], [old, queued],
    ])
    result = _invoke(fixture, [], ci_wait_min=1)

    assert _sleeps(fixture) == ["30", "30"], "final pending verdict exceeded the spent wait budget"
    assert result.returncode == 7, result.stdout + result.stderr
    assert NOT_CERTIFIED in result.stderr
    assert "MERGE-ASK:" not in result.stdout
    assert _runs_reads(fixture) == 4


@pytest.mark.parametrize("state", ["UNSTABLE", "BLOCKED", "UNKNOWN"])
def test_final_merge_state_waits_then_certifies(tmp_path: Path, state: str) -> None:
    fixture = _fixture(tmp_path)
    fixture.env["GH_MERGE_STATE_SEQUENCE"] = json.dumps(["CLEAN", state, state, "CLEAN"])
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps([
        [_run(551, READY_HEAD)], [_run(551, READY_HEAD)],
        [_run(552, READY_HEAD)], [_run(553, READY_HEAD)],
    ])
    result = _invoke(fixture, [])

    assert result.returncode == 0, "transient final merge state refused instead of waiting: " + result.stderr
    assert _sleeps(fixture) == ["30"]
    assert _runs_reads(fixture) == 4
    assert f"head={READY_HEAD} run=553 (CI)" in result.stdout
    assert "run=551 (CI)" not in result.stdout


@pytest.mark.parametrize("state", ["UNSTABLE", "BLOCKED", "UNKNOWN"])
def test_final_merge_state_exhausts_shared_wait_budget(tmp_path: Path, state: str) -> None:
    fixture = _fixture(tmp_path)
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps([[], [_run(551, READY_HEAD)]])
    result = _invoke(fixture, [], merge_state=state)

    assert _sleeps(fixture) == ["30", "30"], "transient merge state did not use the remaining wait budget"
    assert result.returncode == 2, result.stderr
    assert f"roll-land: merge state {state}" in result.stderr
    if state == "UNKNOWN":
        assert "(GitHub still computing; retry)" in result.stderr
    assert NOT_CERTIFIED in result.stderr
    assert "MERGE-ASK:" not in result.stdout
    assert _runs_reads(fixture) == 5


def test_final_real_refusal_does_not_wait(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    failed = dict(_run(552, READY_HEAD), conclusion="failure")
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps([
        [_run(551, READY_HEAD)], [failed], [_run(553, READY_HEAD)],
    ])
    result = _invoke(fixture, [])

    assert result.returncode == 7, "real final refusal was retried: " + result.stdout + result.stderr
    assert "failure" in result.stderr
    assert NOT_CERTIFIED in result.stderr
    assert "MERGE-ASK:" not in result.stdout
    assert _sleeps(fixture) == []
    assert _runs_reads(fixture) == 2



@pytest.mark.parametrize("case", ["in-progress", "none-yet"])
def test_ci_still_pending_at_the_bound_is_not_certified(
    tmp_path: Path, case: str
) -> None:
    # CI on the flipped head never finishes (or never appears) inside the
    # 1-minute bound: two 30-second waits, three polls, then the run stops,
    # names the last verdict's reason, the bound and the fix, and prints no
    # MERGE-ASK.
    fixture = _fixture(tmp_path)
    runs = [_in_progress(571, READY_HEAD)] if case == "in-progress" else []
    result = _invoke(fixture, runs, ci_wait_min=1)

    reason = (
        "run 571 (CI) status=in_progress conclusion=None"
        if case == "in-progress"
        else _missing(READY_HEAD)
    )
    _not_certified_by(result, "roll-land: " + reason)
    assert STILL_PENDING.format(head=READY_HEAD, minutes=1) in result.stderr
    assert _sleeps(fixture) == ["30", "30"], _sleeps(fixture)
    assert _runs_reads(fixture) == 3


def test_the_wait_bound_defaults_to_sixty_minutes(tmp_path: Path) -> None:
    # Without --ci-wait-min the flip run waits 60 minutes: 120 30-second
    # waits between polls.
    fixture = _fixture(tmp_path)
    result = _invoke(
        fixture, [_in_progress(581, READY_HEAD)], ci_wait_min=None, timeout=1200
    )

    assert result.returncode == 7, result.stdout + result.stderr
    assert "MERGE-ASK:" not in result.stdout
    assert STILL_PENDING.format(head=READY_HEAD, minutes=60) in result.stderr
    assert NOT_CERTIFIED in result.stderr
    assert _sleeps(fixture) == ["30"] * 120, len(_sleeps(fixture))


# Each GitHub read in the CI wait: the env var that fails it in the gh shim,
# the shim's error line, and the line roll-land prints once the tries run out.
# Each GitHub read in the CI wait: the env var that fails it in the gh shim,
# the count of the first read of it that poll 2 makes (the identity is read
# once for the pin before the wait), and the line roll-land prints once the
# tries run out.
FAILED_READS = {
    "view": ("GH_FULL_VIEW_FAIL_AT", 2, "roll-land: could not read PR 42 from GitHub"),
    "runs": (
        "GH_RUNS_FAIL_AT",
        2,
        "roll-land: gh api --paginate --slurp repos/owner/repo/actions/runs?head_sha="
        f"{READY_HEAD}&per_page=100 exited 1: gh: runs read failed",
    ),
    "identity": (
        "GH_IDENTITY_FAIL_AT",
        3,
        "roll-land: roll_land_identity_unreadable: gh api graphql exited 1: gh: identity read failed",
    ),
}


@pytest.mark.parametrize("read", sorted(FAILED_READS))
def test_a_failed_read_during_the_wait_is_retried(tmp_path: Path, read: str) -> None:
    # Poll 1 finds CI on the flipped head running. On poll 2 one GitHub read
    # fails, once: a refused verdict like any other, retried 2 seconds later,
    # never an exit that leaves the ready PR with no fix named. Poll 3 reads
    # CI green and certifies.
    env_name, first, _ = FAILED_READS[read]
    fixture = _fixture(tmp_path)
    fixture.env[env_name] = str(first)
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps(
        [[_in_progress(611, READY_HEAD)], [_run(611, READY_HEAD)]]
    )
    result = _invoke(fixture, [], ci_wait_min=10)

    assert result.returncode == 0, (
        f"a failed {read} read during the CI wait ended the flip run: "
        f"rc={result.returncode}, stderr={result.stderr!r}"
    )
    assert (
        f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=611 (CI)" in result.stdout
    )
    assert _sleeps(fixture) == ["30", "2"], _sleeps(fixture)
    assert "not certified" not in result.stderr


@pytest.mark.parametrize("read", sorted(FAILED_READS))
def test_a_read_that_keeps_failing_ends_not_certified(
    tmp_path: Path, read: str
) -> None:
    # Poll 1 finds CI running; from poll 2 on one GitHub read fails every
    # time. Each failure is a refused verdict: 8 tries in all, then the run
    # names the failed read and the undo-then-reflip fix, and prints no
    # MERGE-ASK.
    env_name, first, refusal = FAILED_READS[read]
    fixture = _fixture(tmp_path)
    fixture.env[env_name] = ",".join(str(n) for n in range(first, first + 40))
    result = _invoke(fixture, [_in_progress(612, READY_HEAD)], ci_wait_min=10)

    _not_certified_by(result, refusal)
    assert _sleeps(fixture) == ["30"] + ["2"] * 7, _sleeps(fixture)


@pytest.mark.parametrize(
    "states, certified",
    [(["BLOCKED", "BLOCKED", "CLEAN"], True), (["CLEAN", "CLEAN", "DIRTY"], False)],
    ids=["blocked-while-ci-runs", "dirty-after-ci"],
)
def test_merge_state_is_read_after_ci_finishes(
    tmp_path: Path, states: list[str], certified: bool
) -> None:
    # Two polls of the wait (CI running, then green), then the final view.
    # While CI runs, a branch that requires checks reads BLOCKED; only the
    # merge state in the view read once CI has finished is judged.
    fixture = _fixture(tmp_path)
    fixture.env["GH_MERGE_STATE_SEQUENCE"] = json.dumps(states)
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps(
        [[_in_progress(613, READY_HEAD)], [_run(613, READY_HEAD)]]
    )
    result = _invoke(fixture, [], ci_wait_min=10)

    count = Path(fixture.env["GH_FULL_VIEW_COUNT"]).read_text(encoding="utf-8")
    assert count == "3", f"expected two polls and the final view, got {count}"
    if certified:
        assert result.returncode == 0, (
            "the merge state read while CI ran was judged instead of the one "
            f"read after: rc={result.returncode}, stderr={result.stderr!r}"
        )
        assert (
            f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=613 (CI)"
            in result.stdout
        )
    else:
        assert result.returncode == 2, (
            "a merge state DIRTY once CI finished was not refused: "
            f"rc={result.returncode}, stdout={result.stdout!r}"
        )
        assert "roll-land: merge state DIRTY" in result.stderr
        assert NOT_CERTIFIED in result.stderr
        assert "MERGE-ASK:" not in result.stdout


def test_head_pushed_during_the_wait_is_refused_by_name(tmp_path: Path) -> None:
    # CI on the flipped head is still running when LATER_HEAD is pushed, and
    # LATER_HEAD's own post-READY CI is green. Only the flipped head is ever
    # certified, so the push is refused by name, at once and not at the bound.
    fixture = _fixture(tmp_path)
    running = _in_progress(591, READY_HEAD)
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps(
        [[running], [running], [running, _run(592, LATER_HEAD)]]
    )
    fixture.env["REMOTE_HEAD_AFTER_RUNS_CALL"] = f"2:{LATER_HEAD}"
    result = _invoke(
        fixture,
        [],
        ci_wait_min=10,
        head_files={READY_HEAD: [CI_PATH], LATER_HEAD: [CI_PATH]},
    )

    assert result.returncode == 7, (
        "a head pushed during the wait was certified: "
        f"rc={result.returncode}, stdout={result.stdout!r}"
    )
    assert "MERGE-ASK:" not in result.stdout
    assert (
        f"roll_land_head_changed_after_ready: PR head {LATER_HEAD} is not the "
        f"head this run flipped ready ({READY_HEAD}); nothing is certified"
    ) in result.stderr
    assert NOT_CERTIFIED in result.stderr
    assert "still pending" not in result.stderr
    assert _sleeps(fixture).count("30") == 2, _sleeps(fixture)


def test_a_run_on_another_head_never_ends_the_wait(tmp_path: Path) -> None:
    # A green post-READY run on another sha of the branch is there from the
    # first poll. It is not a counting run on the flipped head, so the flip
    # run waits for the flipped head's own run and certifies only that.
    fixture = _fixture(tmp_path)
    other = _run(593, LATER_HEAD)
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps([
        [other],
        [other, _in_progress(594, READY_HEAD)],
        [other, _run(594, READY_HEAD)],
    ])
    result = _invoke(
        fixture,
        [],
        ci_wait_min=10,
        head_files={READY_HEAD: [CI_PATH], LATER_HEAD: [CI_PATH]},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=594 (CI)" in (
        result.stdout
    ), f"a run on another head ended the wait: stdout={result.stdout!r}"
    assert "run=593" not in result.stdout
    assert _sleeps(fixture) == ["30", "30"], _sleeps(fixture)


@pytest.mark.parametrize(
    "value", ["0", "-1", "abc", "", "1.5", "05", "1e3", "1234567890", " 5"]
)
def test_ci_wait_min_must_be_a_positive_integer(tmp_path: Path, value: str) -> None:
    fixture = _fixture(tmp_path)
    result = _invoke(
        fixture,
        [_run(595, READY_HEAD)],
        ci_wait_min=None,
        extra_args=["--ci-wait-min", value],
    )

    assert result.returncode == 2, (
        f"--ci-wait-min {value!r} was accepted: rc={result.returncode}, "
        f"stdout={result.stdout!r}"
    )
    assert "roll-land: --ci-wait-min needs a positive integer of minutes" in (
        result.stderr
    )
    assert "usage: roll-land.sh" in result.stderr
    assert _calls(fixture) == []
    assert not fixture.ready.exists()


def test_flip_takes_no_boundary_from_the_baseline(
    tmp_path: Path,
) -> None:
    # The baseline rewritten after the flip with an earlier READY time. The
    # verdict reads no READY at all (owner decision 2026-11-23): the bound
    # green run on the head certifies, and the baseline changes nothing.
    fixture = _fixture(tmp_path)
    _tamper_baseline(
        fixture, {"ready_head": READY_HEAD, "ready_at": "2026-10-10T12:00:00Z"}
    )
    result = _invoke(fixture, [_run(106, READY_HEAD, created_at=BEFORE_READY_AT)])

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"head={READY_HEAD} run=106 (CI)" in result.stdout


# A timeline whose newest convert_to_draft event is after its newest
# ready_for_review event: the shared READY reader (review_receipts.py
# _transition_ready_time, READY-STALE-CONVERT1) refuses it as stale, but only
# the train certificate reads it now.
STALE_TIMELINE = [
    {"event": "ready_for_review", "created_at": READY_AT},
    {"event": "convert_to_draft", "created_at": "2026-10-10T13:30:00Z"},
]


def test_convert_to_draft_after_the_ready_event_changes_nothing(
    tmp_path: Path,
) -> None:
    # The shape right after `gh pr ready --undo` and a reflip, while GitHub's
    # timeline does not list the new ready_for_review event yet. The verdict
    # reads no timeline (owner decision 2026-11-23): the bound green run on
    # the head certifies it, with no refusal and no retry.
    fixture = _fixture(tmp_path)
    fixture.env["GH_TIMELINE"] = json.dumps(STALE_TIMELINE)
    result = _invoke(fixture, [_bound(108, created_at="2026-10-10T13:05:00Z")])

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [_ask(108)], result.stdout
    assert "latest ready_for_review event is stale" not in result.stderr


def test_a_run_between_two_ready_events_certifies_its_head(
    tmp_path: Path,
) -> None:
    # ready, back to draft, ready again: a green run made between the two
    # ready events is a run of the same head, and it certifies it.
    fixture = _fixture(tmp_path)
    fixture.env["GH_TIMELINE"] = json.dumps([
        {"event": "ready_for_review", "created_at": "2026-10-10T10:00:00Z"},
        {"event": "convert_to_draft", "created_at": "2026-10-10T11:00:00Z"},
        {"event": "ready_for_review", "created_at": READY_AT},
    ])
    between = _invoke(
        fixture, [_run(109, READY_HEAD, created_at="2026-10-10T10:30:00Z")]
    )
    assert between.returncode == 0, between.stdout + between.stderr
    assert f"head={READY_HEAD} run=109 (CI)" in between.stdout

    # gh pr ready --undo, then flip it again.
    fixture.ready.unlink()
    after = _invoke(fixture, [_run(110, READY_HEAD)])
    assert after.returncode == 0, after.stdout + after.stderr
    assert f"head={READY_HEAD} run=110 (CI)" in after.stdout


def test_run_on_another_sha_is_refused(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [_run(102, LATER_HEAD)])

    assert result.returncode == 7, (
        "a run on another sha certified the flip: "
        f"rc={result.returncode}, stdout={result.stdout!r}"
    )
    assert _missing(READY_HEAD) in result.stderr
    assert "MERGE-ASK:" not in result.stdout


def test_no_run_on_current_head_is_refused_by_name(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [])

    assert result.returncode == 7, result.stdout + result.stderr
    assert _missing(READY_HEAD) in result.stderr


def test_head_change_across_the_flip_is_refused(tmp_path: Path) -> None:
    # A push lands between the pre-READY read and the read-back: the new head
    # is not the reviewed sha, so nothing is certified and no baseline is kept.
    # Both heads hold ci.yml, so the pre-flip selection requires CI and the
    # run reaches the flip (an empty selection refuses before it).
    fixture = _fixture(tmp_path)
    result = _invoke(
        fixture, [_run(503, LATER_HEAD)], remote_head_after_ready=LATER_HEAD,
        head_files={READY_HEAD: [CI_PATH], LATER_HEAD: [CI_PATH]},
    )

    assert result.returncode == 7, result.stdout + result.stderr
    assert (
        f"roll-land: PR head changed across the READY flip (was {READY_HEAD}, "
        f"now {LATER_HEAD}); nothing is certified"
    ) in result.stderr
    assert "MERGE-ASK:" not in result.stdout
    assert not (fixture.job / "ready-baseline.json").exists()
    assert not fixture.pushed.exists()


def test_reflip_after_a_push_certifies_only_the_new_head_on_its_runs(
    tmp_path: Path,
) -> None:
    # LATER_HEAD is pushed while the PR is a draft, so it is the head this run
    # flips ready. A green run on the earlier head certifies nothing. After
    # gh pr ready --undo, a new flip with a post-READY run on LATER_HEAD
    # certifies it.
    fixture = _fixture(tmp_path)
    _move_head(fixture, LATER_HEAD)
    fixture.local_head.write_text(LATER_HEAD + "\n", encoding="utf-8")
    earlier = _invoke(
        fixture,
        [_run(504, READY_HEAD)],
        head_files={READY_HEAD: [CI_PATH], LATER_HEAD: [CI_PATH]},
    )

    assert earlier.returncode == 7, (
        "a green run on a head that is no longer the PR head was certified: "
        f"rc={earlier.returncode}, stdout={earlier.stdout!r}"
    )
    assert _missing(LATER_HEAD) in earlier.stderr
    assert "MERGE-ASK:" not in earlier.stdout

    fixture.ready.unlink()
    fixture.env["READY_AT"] = SECOND_READY_AT
    current = _invoke(
        fixture, [_run(505, LATER_HEAD, created_at="2026-10-11T14:00:01Z")]
    )
    assert current.returncode == 0, current.stdout + current.stderr
    assert f"MERGE-ASK: owner/repo #42 head={LATER_HEAD} run=505 (CI)" in current.stdout


@pytest.mark.parametrize(
    "recorded",
    [None, "not json", '{"ready_head": "short"}', '{"anchor_head": "' + "b" * 40 + '"}'],
    ids=["missing", "not-json", "short-head", "other-field"],
)
def test_a_prior_baseline_of_any_content_never_steers_a_flip(
    tmp_path: Path, recorded: str | None
) -> None:
    # Certification reads no head from any file: a missing or malformed prior
    # baseline is retired, and the flip certifies and records the head it
    # flipped.
    fixture = _fixture(tmp_path)
    if recorded is not None:
        (fixture.job / "ready-baseline.json").write_text(recorded, encoding="utf-8")
    result = _invoke(fixture, [_run(505, READY_HEAD)])

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=505 (CI)" in result.stdout
    assert json.loads((fixture.job / "ready-baseline.json").read_text()) == {
        "ready_head": READY_HEAD
    }


def test_planted_baseline_symlink_is_refused_before_ready(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    outside = tmp_path / "outside-baseline.json"
    outside.write_text("outside stays unchanged\n", encoding="utf-8")
    (fixture.job / "ready-baseline.json").symlink_to(outside)

    result = _invoke(fixture, [_run(202, READY_HEAD)])

    assert result.returncode == 7, result.stdout + result.stderr
    assert not fixture.ready.exists(), "symlink refusal happened after READY"
    assert not fixture.pushed.exists(), "symlink refusal happened after push"
    assert "baseline path is not a stable regular file" in result.stderr
    assert outside.read_text(encoding="utf-8") == "outside stays unchanged\n"


def test_non_regular_baseline_is_refused_before_ready(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    (fixture.job / "ready-baseline.json").mkdir()

    result = _invoke(fixture, [_run(203, READY_HEAD)])

    assert result.returncode == 7, result.stdout + result.stderr
    assert not fixture.ready.exists(), "non-regular refusal happened after READY"
    assert not fixture.pushed.exists(), "non-regular refusal happened after push"
    assert "baseline path is not a stable regular file" in result.stderr


def test_hard_linked_baseline_is_refused_before_ready(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    outside = tmp_path / "outside-baseline.json"
    outside.write_text("outside stays unchanged\n", encoding="utf-8")
    os.link(outside, fixture.job / "ready-baseline.json")

    result = _invoke(fixture, [_run(204, READY_HEAD)])

    assert result.returncode == 7, result.stdout + result.stderr
    assert not fixture.ready.exists(), "hard-link refusal happened after READY"
    assert not fixture.pushed.exists(), "hard-link refusal happened after push"
    assert "baseline path is not a stable regular file" in result.stderr
    assert outside.read_text(encoding="utf-8") == "outside stays unchanged\n"
    assert outside.stat().st_nlink == 2


def _assert_retired_and_certified(
    fixture: Fixture, result: subprocess.CompletedProcess[str], run_id: int
) -> None:
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"head={READY_HEAD} run={run_id} (CI)" in result.stdout
    recorded = json.loads((fixture.job / "ready-baseline.json").read_text())
    assert recorded == {"ready_head": READY_HEAD}


def test_swap_after_quarantine_verification_destroys_nothing(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    baseline = fixture.job / "ready-baseline.json"
    baseline.write_text(ORIGINAL_BASELINE, encoding="utf-8")
    (fixture.job / "retirement-replacement.json").write_text(
        PLANTED, encoding="utf-8"
    )
    swap = """\
    os.rename(
        quarantine_name,
        "retirement-original.json",
        src_dir_fd=row_fd,
        dst_dir_fd=row_fd,
    )
    os.rename(
        "retirement-replacement.json",
        quarantine_name,
        src_dir_fd=row_fd,
        dst_dir_fd=row_fd,
    )
"""
    swapping_script = _script_after_verification(tmp_path, swap)

    result = _invoke(fixture, [_run(205, READY_HEAD)], script=swapping_script)

    quarantined = list(fixture.job.glob(QUARANTINE_GLOB))
    assert [path.read_text(encoding="utf-8") for path in quarantined] == [
        PLANTED
    ], (
        "a file swapped in after quarantine verification was destroyed: "
        f"rc={result.returncode}, stderr={result.stderr!r}"
    )
    assert (
        fixture.job / "retirement-original.json"
    ).read_text(encoding="utf-8") == ORIGINAL_BASELINE
    _assert_retired_and_certified(fixture, result, 205)


def test_post_verification_unlink_and_plant_never_destroys_the_replacement(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    (fixture.job / "ready-baseline.json").write_text(
        ORIGINAL_BASELINE, encoding="utf-8"
    )
    unlink_and_plant = """\
    os.unlink(quarantine_name, dir_fd=row_fd)
    planted_fd=os.open(
        quarantine_name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o600,
        dir_fd=row_fd,
    )
    os.write(planted_fd, b"planted replacement\\n")
    os.close(planted_fd)
"""
    racing_script = _script_after_verification(tmp_path, unlink_and_plant)

    result = _invoke(fixture, [_run(206, READY_HEAD)], script=racing_script)

    quarantined = list(fixture.job.glob(QUARANTINE_GLOB))
    assert [path.read_text(encoding="utf-8") for path in quarantined] == [
        PLANTED
    ], (
        "a file planted at the verified quarantine name was destroyed: "
        f"rc={result.returncode}, stdout={result.stdout!r}, "
        f"stderr={result.stderr!r}"
    )
    _assert_retired_and_certified(fixture, result, 206)


def test_two_ready_cycles_retire_the_first_baseline(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    first = _invoke(fixture, [_run(301, READY_HEAD)])
    assert first.returncode == 0, first.stdout + first.stderr
    assert f"head={READY_HEAD} run=301 (CI)" in first.stdout

    fixture.ready.unlink()
    fixture.local_head.write_text(LATER_HEAD + "\n", encoding="utf-8")
    _move_head(fixture, LATER_HEAD)
    fixture.env["READY_AT"] = SECOND_READY_AT
    second = _invoke(
        fixture, [_run(302, LATER_HEAD, created_at="2026-10-11T14:00:01Z")]
    )

    assert second.returncode == 0, second.stdout + second.stderr
    assert f"head={LATER_HEAD} run=302 (CI)" in second.stdout
    recorded = json.loads((fixture.job / "ready-baseline.json").read_text())
    assert recorded == {"ready_head": LATER_HEAD}
    quarantined = list(fixture.job.glob(QUARANTINE_GLOB))
    assert [json.loads(path.read_text()) for path in quarantined] == [
        {"ready_head": READY_HEAD}
    ], "the retired first baseline must stay in place, never unlinked"
    assert not fixture.pushed.exists()


def test_earlier_cycles_run_certifies_a_later_flip_of_the_same_head(
    tmp_path: Path,
) -> None:
    # The PR goes back to draft and is flipped again on the same head. The
    # run the first flip started is a green full run of that head, so it
    # certifies the second flip too: one run per head (owner decision 2026-11-23).
    fixture = _fixture(tmp_path)
    first = _invoke(fixture, [_run(311, READY_HEAD)])
    assert first.returncode == 0, first.stdout + first.stderr

    fixture.ready.unlink()
    fixture.env["READY_AT"] = SECOND_READY_AT
    second = _invoke(fixture, [_run(311, READY_HEAD)])

    assert second.returncode == 0, second.stdout + second.stderr
    assert f"head={READY_HEAD} run=311 (CI)" in second.stdout


# No workflow file at the head has this id.
UNRELATED_WORKFLOW_ID = 99


def _assert_unrelated_workflow_run_is_ignored(
    tmp_path: Path, unrelated: dict[str, object]
) -> None:
    # A run that is not bound to this pull request (here, one with no event)
    # is dropped by merge-pr's run binding before anything judges it, so it
    # never blocks certifying the bound run on the certified head.
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [unrelated, _run(1001, READY_HEAD)])

    assert result.returncode == 0, (
        "an unbound run blocked certification: "
        f"rc={result.returncode}, stderr={result.stderr!r}"
    )
    assert f"head={READY_HEAD} run=1001 (CI)" in result.stdout


def test_unrelated_workflow_run_with_invalid_created_at_refuses_as_merge_pr_does(
    tmp_path: Path,
) -> None:
    # merge-pr reads the created_at of every bound run on the head, of any
    # workflow, and refuses one it cannot read. roll-land asks merge-pr's own
    # verdict, so it refuses too and asks for no merge that merge-pr would
    # refuse.
    unrelated = _run(1002, READY_HEAD)
    unrelated.update(
        workflow_id=UNRELATED_WORKFLOW_ID, created_at="not-a-timestamp"
    )
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [unrelated, _run(1001, READY_HEAD)])

    _not_certified_by(
        result,
        _judge_refuses(
            "workflow_run.created_at is not an ISO timestamp: 'not-a-timestamp'"
        ),
    )


def test_unrelated_workflow_run_without_event_is_ignored(tmp_path: Path) -> None:
    unrelated = _run(1003, READY_HEAD)
    unrelated["workflow_id"] = UNRELATED_WORKFLOW_ID
    del unrelated["event"]
    _assert_unrelated_workflow_run_is_ignored(tmp_path, unrelated)


def test_detached_placeholder_replacement_is_never_destroyed(tmp_path: Path) -> None:
    # A file planted at the quarantine name just before the rename must make
    # the rename refuse, never be replaced by it.
    fixture, baseline, result, lines = _race(tmp_path, "plant")
    planted = _raced_path(fixture, lines, "planted")

    assert planted.exists(), (
        "the planted replacement was destroyed by the quarantine rename: "
        f"rc={result.returncode}, stdout={result.stdout!r}"
    )
    assert planted.read_text(encoding="utf-8") == PLANTED
    _assert_refused_before_ready(fixture, result)
    assert baseline.read_text(encoding="utf-8") == ORIGINAL_BASELINE
    assert (
        "roll-land: reason: READY baseline quarantine destination already exists"
        in result.stderr
    )


def test_failed_quarantine_cleanup_never_unlinks_a_planted_replacement(
    tmp_path: Path,
) -> None:
    fixture, baseline, result, lines = _race(tmp_path, "plant-then-fail")
    planted = _raced_path(fixture, lines, "planted")

    assert planted.exists(), (
        "cleanup after a failed quarantine rename unlinked a planted file: "
        f"rc={result.returncode}, stderr={result.stderr!r}"
    )
    assert planted.read_text(encoding="utf-8") == PLANTED
    _assert_refused_before_ready(fixture, result)
    assert baseline.read_text(encoding="utf-8") == ORIGINAL_BASELINE
    assert "roll-land: reason: prior READY baseline could not be retired" in (
        result.stderr
    )


def test_missing_no_replace_primitive_refuses_without_replacing_rename(
    tmp_path: Path,
) -> None:
    fixture, baseline, result, lines = _race(tmp_path, "missing-primitive")

    _assert_refused_before_ready(fixture, result)
    assert baseline.read_text(encoding="utf-8") == ORIGINAL_BASELINE
    assert not [line for line in lines if line.startswith("replacing-rename")]
    assert UNAVAILABLE_REASON in result.stderr


def test_unsupported_no_replace_errno_refuses_by_name(tmp_path: Path) -> None:
    fixture, baseline, result, lines = _race(tmp_path, "unsupported-errno")

    _assert_refused_before_ready(fixture, result)
    assert baseline.read_text(encoding="utf-8") == ORIGINAL_BASELINE
    assert "no-replace-call" in lines
    assert not [line for line in lines if line.startswith("replacing-rename")]
    assert UNAVAILABLE_REASON in result.stderr


def test_unknown_platform_refuses_without_replacing_rename(tmp_path: Path) -> None:
    fixture, baseline, result, lines = _race(tmp_path, "unknown-os")

    _assert_refused_before_ready(fixture, result)
    assert baseline.read_text(encoding="utf-8") == ORIGINAL_BASELINE
    assert not [line for line in lines if line.startswith("replacing-rename")]
    assert UNAVAILABLE_REASON in result.stderr


def test_source_swap_at_quarantine_rename_is_refused_and_kept(
    tmp_path: Path,
) -> None:
    # The inspected baseline is swapped for another file just before the
    # rename: the identity check refuses, and neither file is unlinked.
    fixture, baseline, result, lines = _race(tmp_path, "swap-source")
    _raced_path(fixture, lines, "swapped")

    _assert_refused_before_ready(fixture, result)
    assert (
        "roll-land: reason: prior READY baseline changed during quarantine"
        in result.stderr
    )
    assert not baseline.exists()
    assert (
        fixture.job / "retirement-original.json"
    ).read_text(encoding="utf-8") == ORIGINAL_BASELINE
    quarantined = list(fixture.job.glob(QUARANTINE_GLOB))
    assert [path.read_text(encoding="utf-8") for path in quarantined] == [
        "swapped baseline\n"
    ]


def _assert_new_baseline_refused(
    result: subprocess.CompletedProcess[str],
) -> None:
    assert result.returncode == 7, (
        f"the new baseline write was not refused: rc={result.returncode}, "
        f"stdout={result.stdout!r}, stderr={result.stderr!r}"
    )
    assert "READY baseline path was not exclusive" in result.stderr
    assert "MERGE-ASK:" not in result.stdout


def test_file_planted_before_baseline_create_is_never_overwritten(
    tmp_path: Path,
) -> None:
    # A regular file planted at ready-baseline.json after retirement and
    # before the new baseline is created must make the create refuse.
    fixture, baseline, result, lines = _race(
        tmp_path, "plant-at-create", prior_baseline=False
    )

    assert lines == ["planted-at-create"], f"create hook did not fire once: {lines}"
    assert baseline.read_text(encoding="utf-8") == PLANTED, (
        "the new baseline write overwrote a file planted at its path: "
        f"rc={result.returncode}, stdout={result.stdout!r}, "
        f"content={baseline.read_text(encoding='utf-8')!r}"
    )
    _assert_new_baseline_refused(result)


def test_symlink_planted_before_baseline_create_is_never_followed(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside-target.json"
    outside.write_text("outside stays unchanged\n", encoding="utf-8")
    fixture, baseline, result, lines = _race(
        tmp_path,
        "symlink-at-create",
        prior_baseline=False,
        extra_env={"ROLL_LAND_RACE_OUTSIDE": str(outside)},
    )

    assert lines == ["symlinked-at-create"], f"create hook did not fire once: {lines}"
    assert outside.read_text(encoding="utf-8") == "outside stays unchanged\n", (
        "the new baseline write followed a symlink planted at its path: "
        f"rc={result.returncode}, stdout={result.stdout!r}, "
        f"outside={outside.read_text(encoding='utf-8')!r}"
    )
    assert baseline.is_symlink()
    assert os.readlink(baseline) == str(outside)
    _assert_new_baseline_refused(result)


def test_failed_baseline_write_never_unlinks_a_planted_replacement(
    tmp_path: Path,
) -> None:
    # After the exclusive create, a racer renames the created file aside and
    # plants another at its name; then the write fails. Cleanup must leave
    # both files in place.
    fixture, baseline, result, lines = _race(
        tmp_path, "swap-then-fail-fsync", prior_baseline=False
    )

    assert lines == ["swapped-at-fsync"], f"fsync hook did not fire once: {lines}"
    assert baseline.exists(), (
        "cleanup after a failed baseline write unlinked a file planted at its "
        f"path: rc={result.returncode}, stderr={result.stderr!r}"
    )
    assert baseline.read_text(encoding="utf-8") == PLANTED
    aside = fixture.job / "created-aside.json"
    assert json.loads(aside.read_text(encoding="utf-8")) == {
        "ready_head": READY_HEAD,
    }, "the failed baseline must stay in place, never unlinked"
    _assert_new_baseline_refused(result)


# cleanup.log: each exit 7 and each MERGE-ASK line, one timestamped line each,
# and after a certified run's MERGE-ASK lines its item-bound merge-pr line.
CLEANUP_LINE = re.compile(
    r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z roll-land READY (.+)\Z"
)


def _cleanup_entries(fixture: Fixture) -> list[str]:
    """The text of each cleanup.log line, unescaped; every line checked."""
    log = fixture.scratch / "cleanup.log"
    if not log.exists():
        return []
    entries = []
    for line in log.read_text(encoding="utf-8").splitlines():
        match = CLEANUP_LINE.fullmatch(line)
        assert match, line
        entries.append(
            re.sub(
                r"\\(.)",
                lambda escape: {"n": "\n", "r": "\r"}.get(escape.group(1), escape.group(1)),
                match.group(1),
            )
        )
    return entries


def _merge_line(fixture: Fixture) -> str:
    """The merge-pr line a certified run of row READY prints and logs.

    The merge-pr.sh beside the run's roll-land.sh, the PR URL built from
    --repo and the PR number, the certified head, the runner's store and the
    row id as --items, after every MERGE-ASK line and on stderr only.
    """
    return (
        f"roll-land: next: {fixture.script.parent / 'merge-pr.sh'} "
        f"https://github.com/owner/repo/pull/42 {READY_HEAD} "
        f"--receipts {fixture.scratch}/receipts --items READY"
    )


def test_merge_ask_line_is_logged(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [_run(601, READY_HEAD)])
    ask = f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=601 (CI)"
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [ask]
    assert result.stderr.splitlines().count(_merge_line(fixture)) == 1, result.stderr
    assert _cleanup_entries(fixture) == [ask, _merge_line(fixture)]


def test_exit_7_before_the_flip_is_logged_with_its_reason(tmp_path: Path) -> None:
    fixture = _rerun_fixture(tmp_path)
    result = _invoke(fixture, [_run(503, READY_HEAD)])
    assert result.returncode == 7, result.stdout + result.stderr
    assert _cleanup_entries(fixture) == [f"exit-7: {RERUN_REFUSAL}"]


def test_not_certified_exit_7_logs_every_reason_line_and_the_fix(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [_run(102, LATER_HEAD)])
    assert result.returncode == 7, result.stdout + result.stderr
    entries = _cleanup_entries(fixture)
    assert len(entries) == 1, entries
    assert entries[0].startswith("exit-7: roll-land: "), entries
    reason = entries[0][len("exit-7: "):]
    # One log line holds every line the exit printed, the fix last.
    assert "\n" in reason
    assert reason.endswith("\n" + NOT_CERTIFIED)
    assert result.stderr.endswith(reason + "\n"), (reason, result.stderr)
    assert _missing(READY_HEAD) in reason


def test_merge_state_refusal_is_not_an_exit_7_and_is_not_logged(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [_run(613, READY_HEAD)], merge_state="BLOCKED")
    assert result.returncode == 2, result.stdout + result.stderr
    assert NOT_CERTIFIED in result.stderr
    assert _cleanup_entries(fixture) == []


@pytest.mark.parametrize("case", ["merge-ask", "exit-7"])
@pytest.mark.parametrize("spoil", ["directory", "read-only-file", "symlink"])
def test_unwritable_cleanup_log_changes_nothing(
    tmp_path: Path, case: str, spoil: str
) -> None:
    def run(root: Path) -> subprocess.CompletedProcess[str]:
        root.mkdir()
        fixture = _rerun_fixture(root) if case == "exit-7" else _fixture(root)
        log = fixture.scratch / "cleanup.log"
        if root.name == "spoiled":
            if spoil == "directory":
                log.mkdir()
            elif spoil == "read-only-file":
                log.write_text("", encoding="utf-8")
                log.chmod(0o444)
            else:
                (root / "target.log").write_text("", encoding="utf-8")
                log.symlink_to(root / "target.log")
        result = _invoke(fixture, [_run(601, READY_HEAD)])
        if root.name == "spoiled":
            if spoil == "directory":
                assert list(log.iterdir()) == []
            elif spoil == "read-only-file":
                assert log.read_text(encoding="utf-8") == ""
            else:
                assert (root / "target.log").read_text(encoding="utf-8") == ""
        elif case == "merge-ask":
            assert _cleanup_entries(fixture) == [
                f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=601 (CI)",
                _merge_line(fixture),
            ]
        else:
            assert len(_cleanup_entries(fixture)) == 1
        return result

    logged = run(tmp_path / "logged")
    dropped = run(tmp_path / "spoiled")
    assert logged.returncode == (0 if case == "merge-ask" else 7)

    def text(result: subprocess.CompletedProcess[str], root: Path) -> tuple:
        return (
            result.returncode,
            result.stdout.replace(str(root), "<root>"),
            result.stderr.replace(str(root), "<root>"),
        )

    assert text(dropped, tmp_path / "spoiled") == text(logged, tmp_path / "logged")


# A short write. A python3 shim first on PATH puts the logger alone (the
# python3 run whose arguments name cleanup.log) under RLIMIT_FSIZE, so only
# part of the line can land: Linux stops the write at the limit's offset,
# macOS caps a fresh append descriptor's write at the limit's byte count, and
# either way the next write fails with EFBIG. cleanup.log is never shortened:
# the fragment stays, and the next line closes it with a newline first.
SHORT_WRITE_PREFIX = b"2026-01-01T00:00:00Z roll-land READY pad\n"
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


@pytest.mark.parametrize("case", ["merge-ask", "exit-7"])
def test_a_torn_tail_is_closed_by_the_next_line(tmp_path: Path, case: str) -> None:
    real = shutil.which("python3")
    assert real

    def run(root: Path, log_bytes: bytes, *, limited: bool) -> tuple:
        root.mkdir()
        fixture = _rerun_fixture(root) if case == "exit-7" else _fixture(root)
        log = fixture.scratch / "cleanup.log"
        log.write_bytes(log_bytes)
        shim = root / "bin" / "python3"
        shim.write_text(
            SHORT_WRITE_SHIM.format(python=sys.executable, real=real), encoding="utf-8"
        )
        shim.chmod(0o755)
        if limited:
            fixture.env.update(
                SHORT_WRITE_LOG=str(log), SHORT_WRITE_LIMIT=str(SHORT_WRITE_LIMIT)
            )
        result = _invoke(fixture, [_run(601, READY_HEAD)])
        return fixture, (
            result.returncode,
            result.stdout.replace(str(root), "<root>"),
            result.stderr.replace(str(root), "<root>"),
        )

    logged_fixture, logged = run(tmp_path / "logged", SHORT_WRITE_PREFIX, limited=False)
    assert logged[0] == (0 if case == "merge-ask" else 7)
    written = (logged_fixture.scratch / "cleanup.log").read_bytes()
    assert written.startswith(SHORT_WRITE_PREFIX)
    # The line cannot fit under the limit, from either end.
    assert len(written) - len(SHORT_WRITE_PREFIX) > SHORT_WRITE_LIMIT

    short_fixture, short = run(tmp_path / "short", SHORT_WRITE_PREFIX, limited=True)
    assert short == logged
    # The fragment stays after the prior content, with no newline. Where the
    # limit bites differs by platform (Linux stops at the limit's offset, macOS
    # at its byte count), so only its shape is pinned: non-empty, and the
    # leading bytes of the first line the unlimited run wrote, with the
    # timestamp and the run's root masked.
    left = (short_fixture.scratch / "cleanup.log").read_bytes()
    assert left.startswith(SHORT_WRITE_PREFIX)
    fragment = left[len(SHORT_WRITE_PREFIX):]
    # Each line is its own limited write. An exit 7 logs one line; a certified
    # run logs its MERGE-ASK line, then its merge-pr line. On Linux every write
    # past the limit's offset fails, so only the first line's fragment lands;
    # on macOS each write is capped at the limit's byte count, so a later line
    # first closes the fragment before it and leaves its own. Either way the
    # log ends in a fragment with no newline, no piece is empty, and each piece
    # is the leading bytes of the matching line the unlimited run wrote.
    assert fragment and not fragment.endswith(b"\n"), left
    pieces = fragment.split(b"\n")
    full = written[len(SHORT_WRITE_PREFIX):].split(b"\n")
    assert full[-1] == b"", written
    full = full[:-1]
    assert all(pieces), left
    assert len(pieces) <= len(full), (pieces, full)

    def masked(raw: bytes, root: Path) -> bytes:
        raw = re.sub(rb"\d", b"0", raw[:20]) + raw[20:]
        return raw.replace(str(root).encode(), b"<root>")

    for piece, first in zip(pieces, full):
        assert masked(first, tmp_path / "logged").startswith(
            masked(piece, tmp_path / "short")
        ), (piece, first)

    # The next append closes the torn tail: prior content, the fragment, a
    # newline, then the run's lines, each whole on its own line.
    later_fixture, later = run(tmp_path / "later", left, limited=False)
    assert later == logged
    body = (later_fixture.scratch / "cleanup.log").read_bytes()
    assert body.startswith(left + b"\n"), body
    def lines(raw: bytes, root: Path) -> list[str]:
        found = []
        for line in raw.decode("utf-8").splitlines():
            match = CLEANUP_LINE.fullmatch(line)
            assert match, line
            found.append(match.group(1).replace(str(root), "<root>"))
        return found

    assert lines(body[len(left) + 1:], tmp_path / "later") == lines(
        written[len(SHORT_WRITE_PREFIX):], tmp_path / "logged"
    )
    assert lines(written[len(SHORT_WRITE_PREFIX):], tmp_path / "logged")
    if case == "merge-ask":
        logged_lines = lines(written[len(SHORT_WRITE_PREFIX):], tmp_path / "logged")
        assert logged_lines == [
            f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=601 (CI)",
            _merge_line(logged_fixture).replace(str(tmp_path / "logged"), "<root>"),
        ], logged_lines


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


def _exit_7_run(root: Path, prepare=None) -> tuple:
    """One exit-7 run under root, with the seam on PATH. prepare(fixture, log)
    runs first; a callable it returns runs after roll-land exits."""
    root.mkdir()
    fixture = _rerun_fixture(root)
    shim = root / "bin" / "python3"
    shim.write_text(
        SEAM_SHIM.format(python=sys.executable, real=shutil.which("python3")),
        encoding="utf-8",
    )
    shim.chmod(0o755)
    after = prepare(fixture, fixture.scratch / "cleanup.log") if prepare else None
    try:
        result = _invoke(fixture, [_run(601, READY_HEAD)])
    finally:
        if after:
            after()
    return fixture, (
        result.returncode,
        result.stdout.replace(str(root), "<root>"),
        result.stderr.replace(str(root), "<root>"),
    )


def test_a_foreign_append_during_a_failed_write_survives(tmp_path: Path) -> None:
    """A writer that skips the lock appends a whole line after this writer's
    half line, then this writer's write fails. Nothing is cut: the prior
    content, this writer's fragment and the other line all stay."""
    foreign = "2026-01-01T00:00:00Z roll-land READY foreign\n"
    _, logged = _exit_7_run(tmp_path / "logged")
    assert logged[0] == 7

    def race(fixture: Fixture, log: Path) -> None:
        log.write_bytes(SHORT_WRITE_PREFIX)
        fixture.env.update(
            SEAM_LOG=str(log), SEAM_MODE="foreign-append", SEAM_RECORD=foreign
        )

    fixture, raced = _exit_7_run(tmp_path / "raced", race)
    assert raced == logged
    body = (fixture.scratch / "cleanup.log").read_bytes()
    assert body.startswith(SHORT_WRITE_PREFIX)
    assert body.endswith(foreign.encode())
    # This writer's half line is still there, between the two whole lines.
    fragment = body[len(SHORT_WRITE_PREFIX):-len(foreign)]
    assert b" roll-land " in fragment and b"\n" not in fragment


def test_a_busy_log_lock_drops_the_line(tmp_path: Path) -> None:
    """Another appender holds the lock: the line is dropped, nothing waits,
    and exit code, stdout and stderr match the unlocked run."""
    import fcntl

    logged_fixture, logged = _exit_7_run(tmp_path / "logged")
    assert logged[0] == 7
    assert len(_cleanup_entries(logged_fixture)) == 1
    before = SHORT_WRITE_PREFIX

    def hold(fixture: Fixture, log: Path):
        log.write_bytes(before)
        holder = os.open(log, os.O_RDONLY)
        fcntl.flock(holder, fcntl.LOCK_EX)
        return lambda: os.close(holder)

    fixture, busy = _exit_7_run(tmp_path / "busy", hold)
    assert (fixture.scratch / "cleanup.log").read_bytes() == before
    assert busy == logged


def test_a_fifo_log_with_a_reader_gets_nothing(tmp_path: Path) -> None:
    """A FIFO with a reader opens without error, so this reaches the
    regular-file check. The writer opens with O_NONBLOCK, so the open never
    waits on a FIFO; the reader is open first all the same."""
    _, logged = _exit_7_run(tmp_path / "logged")
    assert logged[0] == 7
    got = []

    def fifo(fixture: Fixture, log: Path):
        os.mkfifo(log)
        reader = os.open(log, os.O_RDONLY | os.O_NONBLOCK)
        fixture.env.update(SEAM_LOG=str(log), SEAM_MODE="flock-as-linux")

        def drain() -> None:
            try:
                got.append(os.read(reader, 65536))
            except BlockingIOError:
                got.append(b"")
            finally:
                os.close(reader)

        return drain

    _, dropped = _exit_7_run(tmp_path / "fifo", fifo)
    assert got == [b""]
    assert dropped == logged



# --- The READY gate (CI-FULL-ONCE1, matrix C) ---------------------------------
#
# roll-land.sh (row form) reads the PR once before it posts anything (the
# pre-flip snapshot), runs `review_receipts.py ready <snapshot head>
# <scratch>/receipts <pr>` on that head, and flips only on exit 0. A refusal is
# roll_land_reviews_not_clean with the reader's reason, exit 2, and nothing
# posted (no PR body edit) or flipped (no gh pr ready).

SNAPSHOT_READ = "pr view 42 --repo owner/repo --json isDraft,headRefOid,headRefName"
NOT_CLEAN = "refuse: roll_land_reviews_not_clean: "


def _gate_refused(fixture: Fixture, result: subprocess.CompletedProcess[str], reason: str) -> str:
    """The run refused at the gate with `reason`, posting and flipping nothing."""
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    lines = [line for line in result.stderr.splitlines() if line.startswith(NOT_CLEAN)]
    assert len(lines) == 1, result.stderr
    assert lines[0][len(NOT_CLEAN):].startswith(reason), lines[0]
    assert lines[0].endswith(
        "; nothing was posted and the PR is still a draft: review head "
        f"{fixture.remote_head.read_text(encoding='utf-8').strip()} in both families "
        "(no open BUG), then rerun roll-land"
    ), lines[0]
    calls = _calls(fixture)
    assert not [call for call in calls if call.startswith("pr edit")], calls
    assert not [call for call in calls if call.startswith("pr ready")], calls
    assert not [call for call in calls if "actions/runs" in call], calls
    assert not fixture.ready.exists(), "the PR was flipped ready"
    assert "MERGE-ASK:" not in result.stdout
    return lines[0]


def test_c1_a_clean_pair_on_the_snapshot_head_is_gated_then_posted_then_flipped(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    result = _invoke(fixture, [_run(611, READY_HEAD)])
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=611 (CI)" in result.stdout
    calls = _calls(fixture)
    snapshot = calls.index(SNAPSHOT_READ)
    edit = next(index for index, call in enumerate(calls) if call.startswith("pr edit"))
    ready = next(index for index, call in enumerate(calls) if call.startswith("pr ready"))
    # One pre-flip snapshot, taken before the review block is posted.
    assert snapshot < edit < ready, calls
    assert calls[:ready].count(SNAPSHOT_READ) == 1, calls


HANDOFF = ROOT / "skills/session-handoff"


def _offline(env, *args, stdin=None, code=0):
    result = subprocess.run(args, cwd=ROOT, env=env, input=stdin, capture_output=True, text=True)
    assert result.returncode == code, result.stdout + result.stderr
    return result.stdout + result.stderr


@pytest.fixture
def empty_account(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    tools = tmp_path / "tools"
    tools.mkdir()
    python = tools / "python3"
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o755)
    monkeypatch.syspath_prepend(str(ROOT / "skills/_lib"))
    # Only the fixture can supply a working client, never the host's PATH.
    for name in ("gh", "claude", "omp", "codex", "grok", "curl", "ssh"):
        tool = tools / name
        tool.write_text('#!/bin/sh\necho "$0" >> "$HOME/unexpected-client"\nexit 99\n')
        tool.chmod(0o755)
    assert SCRIPT == ROOT / "scripts/roll-land.sh"
    assert receipt_rig.SOURCE == ROOT / "scripts"
    env = dict(HOME=str(home), XDG_CONFIG_HOME=str(tmp_path / "config"),
               PATH=f"{tools}:/usr/bin:/bin", TMPDIR=str(tmp_path),
               PYTHONDONTWRITEBYTECODE="1", LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull)
    if "GIT_CEILING_DIRECTORIES" in os.environ:
        env["GIT_CEILING_DIRECTORIES"] = os.environ["GIT_CEILING_DIRECTORIES"]
    monkeypatch.setattr(os, "environ", env)
    yield env
    assert not (home / "unexpected-client").exists(), "unexpected external command"


def _readme_setup(env, *, initialize=True):
    section = (ROOT / "README.md").read_text().split("### Set up a new harness root\n", 1)[1]
    section = section.split("\n### ", 1)[0]
    blocks = re.findall(r"^```sh\n(.*?)^```$", section, re.M | re.S)
    script = "".join(block for block in blocks if initialize or "--init-root" not in block)
    script += 'python3 -c \'import os; print(os.environ["HARNESS_ROOT"])\'\n'
    root = Path(_offline(env, "bash", "-e", "-c", script).strip())
    assert root == Path(env["HOME"]) / "harness-root"
    env["HARNESS_ROOT"] = str(root)
    return root


def _account_land(tmp_path, reviewed=(READY_HEAD,)):
    fixture = _fixture(tmp_path, reviewed=reviewed)
    del fixture.env["PUBLIC_OPTICS_PATTERNS"]
    assert shutil.which("gh", path=fixture.env["PATH"]) == str(tmp_path / "bin/gh")
    assert shutil.which("git", path=fixture.env["PATH"]) == str(tmp_path / "bin/git")
    return fixture


def test_readme_landing_and_manual_delivery(empty_account, tmp_path):
    fixture = _account_land(tmp_path)
    env = fixture.env
    root = _readme_setup(env)
    paths = json.loads(_offline(env, "python3", HANDOFF / "harness_paths.py", "--json", "--write"))
    assert Path(paths["harness_root"]) == root
    for key in ("trust_grants_standard", "trust_ladder_standard", "delegation_loop_standard",
                "needs_you_path", "sot_path"):
        assert Path(paths[key]).is_file(), key
    body, = re.findall(r"^```markdown\n(## Scope\n.*?)^```$", (ROOT / "README.md").read_text(), re.M | re.S)
    pr_body = fixture.job / "pr-body.md"
    env["GH_BODY"] = body
    entry = fixture.job / "worktree/scripts/export.sh"
    entry.parent.mkdir()
    entry.write_text("#!/bin/sh\n")
    check = ("python3", ROOT / "skills/orchestrate/pr_body_edit.py", "42", "--check-body", pr_body,
             "--base", "main", "--branch", "feature/export", "--worktree", fixture.job / "worktree")
    for heading in ("Scope", "Evidence"):
        pr_body.write_text(body.replace("## " + heading, "### " + heading))
        assert f"nonempty ## {heading}" in _offline(env, *check, code=2)
    pr_body.write_text(body.replace("scripts/export.sh", "the exporter"))
    assert "scope omits new entry points: scripts/export.sh" in _offline(env, *check, code=2)
    pr_body.write_text(body)
    _offline(env, *check)
    result = _invoke(fixture, [_run(611, READY_HEAD)])
    assert result.returncode == 0, result.stderr
    calls = _calls(fixture)
    edit, = [i for i, call in enumerate(calls) if call.startswith("pr edit ")]
    ready, = [i for i, call in enumerate(calls) if call.startswith("pr ready ")]
    assert calls.index(SNAPSHOT_READ) < edit < ready
    assert any("/actions/runs/611/jobs?" in call for call in calls[ready:])
    assert not any(call.startswith("pr merge ") for call in calls)
    posted = _posted_review(fixture)
    assert body.strip() in posted and "## Review" in posted
    assert _offline(env, "python3", ROOT / "scripts/check-pr-optics.py", "--body", pr_body) == "clean\n"
    ask = f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=611 (CI)"
    assert result.stdout.splitlines() == [ask]
    assert _merge_line(fixture) in result.stderr.splitlines(), result.stderr
    assert _cleanup_entries(fixture) == [ask, _merge_line(fixture)]
    _manual_delivery(fixture)


def _manual_delivery(fixture):
    env, scratch = fixture.env, fixture.scratch
    home = Path(env["HOME"])
    config = Path(env["XDG_CONFIG_HOME"]) / "harness-core"
    assert sorted(p.name for p in config.iterdir()) == [
        "close-evidence.json", "close-paths-meter.json", "close-roots.json"]
    brief = scratch / "packet.md"
    brief.write_text("Report the draft review and READY result for READY. No merge.\n")
    packet = hashlib.sha256(brief.read_bytes()).hexdigest()[:16]
    folder = fixture.job / "worktree"
    launch = (ROOT / "scripts/session-launch.sh", "close", "READY", "--harness", "claude",
              "--model", "claude-opus-5-5", "--name", "close", "--brief", brief,
              "--scratch", scratch, "--cwd", folder)
    printed = _offline(env, *launch)
    *command, prompt = shlex.split(printed)
    assert command == ["cd", str(folder), "&&", "claude", "--model", "claude-opus-5-5", "--name", "close"]
    assert f"{HANDOFF}/SKILL.md in full and run that skill with --write" in prompt
    assert f"Packet: {brief}. Shared scratch: {scratch}." in prompt
    assert f"close-done:{packet}" in prompt

    def outstanding():
        from ledger import store
        ledger = store.open_ledger_readonly(Path(env["LEDGER_DB"]))
        try:
            notes = [e for e in ledger.events(item_id="READY")
                     if e.kind == "item.note" and ":close-" in (e.idempotency_key or "")]
        finally:
            ledger.close()
        owed, = notes
        assert owed.idempotency_key == f"row-item:note:READY:close-owed%3A{packet}"
        assert owed.payload["text"] == f"close owed: packet={brief} scratch={scratch} dir={folder}"
        assert not (scratch / "done.txt").exists()

    outstanding()
    assert _offline(env, *launch) == printed
    outstanding()
    # Synthetic close inputs, not an execution of the printed command.
    transcript = home / ".claude/projects/example/close.jsonl"
    transcript.parent.mkdir(parents=True)
    marker = {"type": "tool_use", "name": "Agent", "input": {"subagent_type": "close-escalation-reviewer"}}
    transcript.write_text(json.dumps({"type": "assistant", "message": {"content": [marker]}}) + "\n")
    (scratch / "spawns.tsv").write_text(
        "2026-10-10T15:00:00Z\tclose\tclaude-opus-5-5\treviewer\tagent://close-escalation-reviewer\n")
    (scratch / "review-READY-sol-r1.txt").write_text("VERDICT: APPROVE\n")
    assert _offline(env, "python3", HANDOFF / "close_ask_rail.py", transcript) == "PASS\n"
    assert "covers 0 merge(s)" in _offline(
        env, "python3", HANDOFF / "single_family_docs_batch.py", "check",
        scratch / "single-family-docs-merges.log", scratch / "single-family-docs-batch-gpt.json")
    head = {"pr_ref": "owner/repo#42"}
    view = json.loads(_offline(env, "gh", "pr", "view", "42", "--repo", "owner/repo",
                               "--json", "isDraft,headRefOid,headRefName"))
    heads = {"drafted": [dict(head, stamped_sha=READY_HEAD)], "live": [dict(head, **view)]}
    assert "PASS" in _offline(env, "python3", HANDOFF / "pr_head_sha_check.py", stdin=json.dumps(heads))
    assert _offline(env, "python3", HANDOFF / "step9_meter_resample.py",
                    stdin='{"stamp": {}, "step9": {}}') == "PASS\n"
    source = scratch / "candidate.md"
    source.write_text("## Session #1\nREADY: reviewed, not merged\n"
                      "| Row | PR | CI |\n| --- | --- | --- |\n| READY | owner/repo#42 | CI 611 green |\n"
                      "spawn ledger:\nTotal: 1\n"
                      "review rounds:\nREADY · sol · r1 · APPROVE · review-READY-sol-r1.txt\n"
                      "<!-- close-stage2:start -->\ndelivery: pending stage2 adapters\n<!-- close-stage2:end -->\n")
    defaults = json.loads((config / "close-paths-meter.json").read_text())["defaults"]
    report = home / defaults["report_dir"].removeprefix("~/")
    stage = report / "2026-10-10-wave-current-session1-stamp-stage1.md"
    _offline(env, "python3", HANDOFF / "stage1_stamp.py", "write", "--path", stage,
             "--session", "1", "--from", source)
    assert "PASS: close records rail clean" in _offline(
        env, "python3", HANDOFF / "close_records_rail.py", stage, "--scratch", scratch,
        "--transcript", transcript)
    _offline(env, "python3", HANDOFF / "delivery.py", "--stage1", stage, "--report-dir", report,
             "--wakeup-body", "READY awaits a merge decision", "--session", "1", "--date", "2026-10-10")
    final = (report / "2026-10-10-wave-current-session1-stamp.md").read_text()
    assert "<!-- close-stage2:start -->\ndelivery: local sent" in final
    assert "delivery: pending" not in final and "READY: reviewed, not merged" in final
    outstanding()


def test_readme_preserves_existing_entries(empty_account, tmp_path):
    env = empty_account
    base = Path(env["XDG_CONFIG_HOME"])
    current, legacy = base / "harness-core", base / "claude-toolkit"
    current.mkdir(parents=True)
    legacy.mkdir()
    old = legacy / "close-evidence.json"
    old.write_text("local evidence")
    link = current / "close-roots.json"
    link.symlink_to(tmp_path / "absent")
    root = _readme_setup(env)
    assert old.read_text() == "local evidence" and not os.path.lexists(current / old.name)
    assert link.is_symlink() and not link.exists()
    optics = root / "scripts/public-optics-patterns.tsv"
    grants = root / "standards/trust-grants.md"
    optics.write_text("local list")
    grants.write_text("local policy")
    old.rename(current / old.name)
    link.rename(legacy / link.name)
    _readme_setup(env, initialize=False)
    assert (current / old.name).read_text() == "local evidence"
    assert (legacy / link.name).is_symlink() and not os.path.lexists(link)
    assert optics.read_text() == "local list" and grants.read_text() == "local policy"


def test_readme_close_declarations_fail_closed(empty_account):
    env = empty_account
    _readme_setup(env)
    for filename, reader, args, reason in (
        ("close-paths-meter.json", "harness_paths.py", [], "invalid close-paths-meter declaration"),
        ("close-evidence.json", "close_records_rail.py", ["-"], "invalid close-evidence declaration"),
        ("close-roots.json", "close_ask_rail.py", ["absent"], "invalid session-root declaration"),
    ):
        path = Path(env["XDG_CONFIG_HOME"]) / "harness-core" / filename
        path.rename(path.with_suffix(".saved"))
        for problem in ("missing", "schema"):
            if problem == "schema":
                path.write_text("{}")
            output = _offline(env, "python3", HANDOFF / reader, *args, code=2)
            assert f"{reason} ({problem}): {path}" in output, output


def test_readme_required_and_advisory_samples(empty_account):
    env = empty_account
    _readme_setup(env)
    path = Path(env["XDG_CONFIG_HOME"]) / "harness-core/close-paths-meter.json"
    declaration = json.loads(path.read_text())
    primary = next(m for m in declaration["meters"] if m["role"] == "primary")
    key = primary["key"]

    def resample(stamp, live, code):
        return _offline(env, "python3", HANDOFF / "step9_meter_resample.py",
                        stdin=json.dumps({"stamp": stamp, "step9": live}), code=code)

    assert "advisory only" in resample({key: "first"}, {key: "second"}, 0)
    # A local installation with a required pool. Never supply stand-in values to delivery.
    primary["required"] = True
    path.write_text(json.dumps(declaration))
    for live in ({}, {key: " "}):
        assert "omitted required key(s) or has blank value(s)" in resample({}, live, 1)
    assert "Final meter mismatch" in resample({key: "first"}, {key: "second"}, 1)
    assert "PASS" in resample({key: "first"}, {key: "first"}, 0)


def test_readme_stale_head_cannot_certify(empty_account, tmp_path):
    fixture = _account_land(tmp_path)
    _readme_setup(fixture.env)
    result = _invoke(fixture, [_run(611, READY_HEAD)], remote_head_after_ready=LATER_HEAD,
                     head_files={READY_HEAD: [CI_PATH], LATER_HEAD: [CI_PATH]})
    assert result.returncode == 7 and "head changed across the READY flip" in result.stderr
    assert "MERGE-ASK:" not in result.stdout and "roll-land: next:" not in result.stderr


def test_readme_probe_in_review_blocks_post(empty_account, tmp_path):
    fixture = _account_land(tmp_path, reviewed=())
    _readme_setup(fixture.env)
    note = {"file": "docs/EXAMPLE_OPTICS_PROBE", "line": 12, "description": "Clarify this.",
            "cell": "nit", "cell_reason": "minor-note"}
    _claude_receipt(fixture.store, READY_HEAD, 1, findings=[note], severity_rubric="v2",
                    hardened_carried=[], cells={"block": 0, "harden": 0, "nit": 1})
    _sol_receipt(fixture.store, READY_HEAD, 1)
    result = _invoke(fixture, [_run(611, READY_HEAD)])
    _gate_refused(fixture, result, "review_render_public_optics: findings")


@pytest.mark.parametrize("problem", ["missing", "malformed", "unreadable"])
def test_readme_optics_refuses_before_post(empty_account, tmp_path, problem):
    fixture = _account_land(tmp_path)
    path = _readme_setup(fixture.env) / "scripts/public-optics-patterns.tsv"
    path.rename(path.with_suffix(".saved"))
    if problem == "malformed":
        path.write_text("pr\tinternals\t-\tprobe\n")
    if problem == "unreadable":
        path.mkdir()
    reason = "malformed pattern list" if problem == "malformed" else f"pattern list {problem}"
    result = _invoke(fixture, [_run(611, READY_HEAD)])
    _gate_refused(fixture, result, "review_render_public_optics: " + reason)


def test_readme_optics_extends_builtins(empty_account, tmp_path):
    _readme_setup(empty_account)
    body = tmp_path / "pr-body.md"
    for text in ("EXAMPLE_OPTICS_PROBE", "typed: synthetic example"):
        body.write_text(text)
        output = _offline(empty_account, "python3", ROOT / "scripts/check-pr-optics.py",
                          "--body", body, code=1)
        assert "refuse: 1 public-optics hit" in output, output


def test_c2_one_family_on_the_head_is_refused_with_nothing_posted(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 1)
    result = _invoke(fixture, [_run(612, READY_HEAD)])
    line = _gate_refused(fixture, result, "receipt_one_family_only: have claude, need claude and gpt")
    assert READY_HEAD in line


def test_c3_an_open_bug_is_refused_naming_its_receipt(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 1)
    sol = _sol_receipt(fixture.store, READY_HEAD, 1, verdict="changes_requested", open_bugs=1)
    result = _invoke(fixture, [_run(613, READY_HEAD)])
    line = _gate_refused(fixture, result, "ready_open_bug: ")
    assert f"{os.path.realpath(sol)} family=gpt open_bugs=1" in line, line


def test_c5_a_pair_on_an_earlier_head_never_readies_a_later_one(tmp_path: Path) -> None:
    """The gate reads the head GitHub reports, not a recorded or local one: a
    pair on READY_HEAD never readies LATER_HEAD, the head the PR now holds."""
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _move_head(fixture, LATER_HEAD)
    fixture.local_head.write_text(LATER_HEAD + "\n", encoding="utf-8")
    result = _invoke(fixture, [_run(614, LATER_HEAD)], head_files={LATER_HEAD: [CI_PATH]})
    line = _gate_refused(fixture, result, "receipt_stale_head: 2 receipt(s) name another commit")
    assert f"none name {LATER_HEAD}" in line


@pytest.mark.parametrize("case", ["missing", "group-writable", "unindexed"])
def test_c6_a_missing_or_refused_store_is_refused_with_nothing_posted(
    tmp_path: Path, case: str
) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    if case == "missing":
        shutil.rmtree(fixture.store)
        reason = "receipt_store_missing: "
    elif case == "group-writable":
        fixture.store.chmod(0o775)
        reason = "receipt_store_permissions: "
    else:
        (fixture.store / "review-run.index").write_text("", encoding="utf-8")
        reason = "receipt_not_indexed: "
    result = _invoke(fixture, [_run(615, READY_HEAD)])
    _gate_refused(fixture, result, reason)


def test_c7_a_push_between_the_gate_and_the_flip_certifies_nothing(tmp_path: Path) -> None:
    """The gate passes on the snapshot head; a push lands at the flip. The
    read-back refuses, and the pushed head, which holds no pair, is never
    certified."""
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    result = _invoke(
        fixture, [_run(616, LATER_HEAD)], remote_head_after_ready=LATER_HEAD,
        head_files={READY_HEAD: [CI_PATH], LATER_HEAD: [CI_PATH]},
    )
    assert result.returncode == 7, (result.returncode, result.stdout, result.stderr)
    assert (
        f"roll-land: PR head changed across the READY flip (was {READY_HEAD}, now "
        f"{LATER_HEAD}); nothing is certified" in result.stderr
    )
    assert "MERGE-ASK:" not in result.stdout
    assert NOT_CLEAN not in result.stderr
    calls = _calls(fixture)
    ready = next(index for index, call in enumerate(calls) if call.startswith("pr ready"))
    assert calls[:ready].count(SNAPSHOT_READ) == 1, calls


def test_c12_a_push_before_the_snapshot_is_gated_on_the_pushed_head(tmp_path: Path) -> None:
    """The head moves to LATER_HEAD after the item-facts read and before the
    snapshot. The gate runs on the snapshot head, which holds no pair, and
    refuses before the review block is posted."""
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _mirror_row_item(
        fixture,
        f'python3 {shlex.quote(str(ROOT / "scripts" / "row_item.py"))} "$@"\n'
        "rc=$?\n"
        f'printf "%s\\n" {LATER_HEAD} > "$GIT_REMOTE_HEAD_STATE"\n'
        "exit $rc",
    )
    fixture.local_head.write_text(LATER_HEAD + "\n", encoding="utf-8")
    result = _invoke(fixture, [_run(617, LATER_HEAD)], head_files={LATER_HEAD: [CI_PATH]})
    line = _gate_refused(fixture, result, "receipt_stale_head: ")
    assert f"none name {LATER_HEAD}" in line


def test_c8_the_dry_run_plans_the_gate_before_the_post_and_the_flip(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [], extra_args=["--dry-run"])
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    gate = [index for index, line in enumerate(lines) if "review_receipts.py ready" in line]
    assert len(gate) == 1, lines
    assert lines[gate[0]] == (
        f"DRY-RUN python3 -I {fixture.script.parent}/review_receipts.py ready "
        f"\\<pre-flip\\ head\\> {fixture.scratch}/receipts 42 --repo owner/repo --render \\<render\\ directory\\>"
    ), lines[gate[0]]
    # The first draft-state read is the pre-flip snapshot (printf %q escapes
    # the field list's commas).
    snapshot = next(
        index for index, line in enumerate(lines)
        if line.startswith("DRY-RUN gh pr view 42 --repo owner/repo --json isDraft")
    )
    append = next(index for index, line in enumerate(lines) if "--append" in line)
    ready = lines.index("DRY-RUN gh pr ready 42 --repo owner/repo")
    assert snapshot < gate[0] < append < ready, lines
    assert _calls(fixture) == []


def test_c13_a_pair_for_another_repository_never_readies_this_one(tmp_path: Path) -> None:
    """The store is shared across repositories: a clean pair for pull request
    42 of foreign/source, on the very head owner/repo #42 holds, is refused,
    because roll-land passes the reader the repository it read the head from."""
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 1, pr_repo="foreign/source")
    _sol_receipt(fixture.store, READY_HEAD, 1, pr_repo="foreign/source")
    result = _invoke(fixture, [_run(620, READY_HEAD)])
    _gate_refused(fixture, result, "receipt_repo_mismatch: foreign/source != owner/repo")


def test_c11_an_unrecognised_family_is_refused_by_the_readers_name(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 1)
    _sol_receipt(fixture.store, READY_HEAD, 1, served_model="gemini-3-pro")
    result = _invoke(fixture, [_run(618, READY_HEAD)])
    line = _gate_refused(fixture, result, "receipt_family_unrecognised: ")
    assert "served_model='gemini-3-pro'" in line


def test_c_a_rerun_after_a_refused_gate_flips_once_the_pair_is_clean(tmp_path: Path) -> None:
    """I3: the refused gate leaves nothing to undo; the rerun, once the second
    family's receipt is on the head, posts the block once and flips once."""
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 1)
    refused = _invoke(fixture, [_run(619, READY_HEAD)])
    _gate_refused(fixture, refused, "receipt_one_family_only: ")
    _sol_receipt(fixture.store, READY_HEAD, 1)
    fixture.calls.unlink()
    rerun = _invoke(fixture, [_run(619, READY_HEAD)])
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    calls = _calls(fixture)
    assert len([call for call in calls if call.startswith("pr edit")]) == 1, calls
    assert len([call for call in calls if call.startswith("pr ready")]) == 1, calls


# --- The required set: the workflows merge-pr.sh requires (CI38, CI12, CSF15) ---
#
# roll-land waits only for the workflows merge-pr.sh requires for the snapshot
# head and the PR's base: scripts/roll_land_required.py reads the PR state and
# the comparison's changed files as merge-pr.sh does, then decides with
# review_receipts.expected_workflows. The shims above serve those reads:
# GH_COMPARE_FILES is the file list, ROLL_LAND_WORKFLOW_TEXTS the workflow
# files at the head.

SKILLS_PATH = ".github/workflows/skills-ci.yml"
SKILLS_WORKFLOW = {"id": 40, "name": "Skills CI", "state": "active", "path": SKILLS_PATH}
# ci.yml and skills-ci.yml filtered as the toolkit's own are: ci.yml runs on
# scripts/** and skills/**, skills-ci.yml only on skills/** and README.md. A
# pull request that changes only scripts/review and its test (the #1370
# shape) never starts a Skills CI run.
CI_FILTERED = (
    "name: CI\non:\n  pull_request:\n"
    "    types: [opened, synchronize, reopened, ready_for_review, labeled]\n"
    "    paths:\n      - 'scripts/**'\n      - 'skills/**'\n"
)
SKILLS_FILTERED = (
    "name: Skills CI\non:\n  pull_request:\n"
    "    types: [opened, synchronize, reopened, ready_for_review]\n"
    "    paths: ['skills/**', 'README.md']\n"
)
REVIEW_ONLY = [["scripts/review", None], ["scripts/tests/test_review_run.py", None]]
BOTH_FILES = {READY_HEAD: [CI_PATH, SKILLS_PATH]}
BASE_OID = "b" * 40
COMPARE_ENDPOINT = f"repos/owner/repo/compare/{BASE_OID}...{READY_HEAD}"
NOTHING_POSTED = "; nothing was posted and the PR is still a draft"
HELPER = ROOT / "scripts" / "roll_land_required.py"


def _skip_line(name: str, path: str) -> str:
    return (
        f"roll-land: skipped: workflow {name} ({path}): its paths filter matches no "
        "file this pull request changes, so merge-pr does not require it and "
        "roll-land does not wait for it"
    )


def _filtered(
    fixture: Fixture,
    files: list[list[str | None]],
    texts: dict[str, str] | None = None,
) -> None:
    """Serve `files` as the PR's changed files and `texts` as its workflows."""
    fixture.env.update(
        ROLL_LAND_WORKFLOW_TEXTS=json.dumps(
            texts if texts is not None else {CI_PATH: CI_FILTERED, SKILLS_PATH: SKILLS_FILTERED}
        ),
        GH_COMPARE_FILES=json.dumps(files),
    )


def _refused_before_any_wait(
    fixture: Fixture, result: subprocess.CompletedProcess[str], reason: str
) -> str:
    """The run refused with `reason` before the flip: nothing posted, flipped or waited for."""
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    lines = [line for line in result.stderr.splitlines() if line.startswith("refuse: ")]
    assert len(lines) == 1, result.stderr
    assert lines[0].startswith("refuse: " + reason), lines[0]
    assert lines[0].endswith(NOTHING_POSTED), lines[0]
    calls = _calls(fixture)
    assert not [call for call in calls if call.startswith("pr edit")], calls
    assert not [call for call in calls if call.startswith("pr ready")], calls
    assert not [call for call in calls if "actions/runs" in call], calls
    assert _sleeps(fixture) == []
    assert not fixture.ready.exists(), "the PR was flipped ready"
    assert "MERGE-ASK:" not in result.stdout
    return lines[0]


def test_a_a_workflow_whose_paths_match_no_pr_file_is_skipped_and_never_waited_for(
    tmp_path: Path,
) -> None:
    # The #1370 shape: only scripts/review and its test changed, so Skills CI
    # never runs; roll-land certifies on CI's run without waiting.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY)
    result = _invoke(
        fixture,
        [_run(1601, READY_HEAD)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=1601 (CI)" in result.stdout
    assert result.stdout.count("MERGE-ASK:") == 1, result.stdout
    assert _skip_line("Skills CI", SKILLS_PATH) in result.stderr.splitlines()
    assert result.stderr.count("roll-land: skipped:") == 1, result.stderr
    assert _sleeps(fixture) == [], "roll-land waited for a run that never starts"
    # The set is read before anything is posted, from merge-pr.sh's compare source.
    calls = _calls(fixture)
    compare = [index for index, call in enumerate(calls) if call.endswith(COMPARE_ENDPOINT)]
    posted = [index for index, call in enumerate(calls) if call.startswith("pr edit")]
    assert compare and posted and compare[0] < posted[0], calls
    assert (
        "api --jq .files[] | [.filename, .previous_filename] | tojson " + COMPARE_ENDPOINT
    ) in calls


def test_b_a_pr_file_in_skills_ci_paths_keeps_skills_ci_required(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    _filtered(fixture, [["skills/x/SKILL.md", None]])
    result = _invoke(
        fixture,
        [_run(1611, READY_HEAD)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    _not_certified_by(
        result, f"roll-land: workflow Skills CI has no run on {READY_HEAD}"
    )
    assert "roll-land: skipped:" not in result.stderr


def test_b_both_path_filtered_workflows_matched_are_both_certified(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    _filtered(fixture, [["skills/x/SKILL.md", None]])
    result = _invoke(
        fixture,
        [_run(1612, READY_HEAD), _run(1613, READY_HEAD, workflow_id=40)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"head={READY_HEAD} run=1612 (CI)" in result.stdout
    assert f"head={READY_HEAD} run=1613 (Skills CI)" in result.stdout
    assert "roll-land: skipped:" not in result.stderr


def test_b_a_renamed_file_counts_under_its_old_name(tmp_path: Path) -> None:
    # README.md moved to docs/readme.md: the old name is in Skills CI's paths,
    # and neither name is in CI's, so Skills CI alone is required.
    fixture = _fixture(tmp_path)
    _filtered(fixture, [["docs/readme.md", "README.md"]])
    result = _invoke(
        fixture,
        [_run(1621, READY_HEAD, workflow_id=40)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"head={READY_HEAD} run=1621 (Skills CI)" in result.stdout
    assert result.stdout.count("MERGE-ASK:") == 1, result.stdout
    assert _skip_line("CI", CI_PATH) in result.stderr.splitlines()


def test_a_a_workflow_whose_paths_ignore_matches_every_pr_file_is_skipped(tmp_path: Path) -> None:
    # Skills CI ignores scripts/**, and every PR file is under it: GitHub never
    # starts Skills CI, so roll-land certifies on CI's run and names the skip.
    fixture = _fixture(tmp_path)
    skills_ignore = "name: Skills CI\non:\n  pull_request:\n    paths-ignore: ['scripts/**']\n"
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: CI_FILTERED, SKILLS_PATH: skills_ignore})
    result = _invoke(
        fixture,
        [_run(1641, READY_HEAD)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=1641 (CI)" in result.stdout
    assert (
        f"roll-land: skipped: workflow Skills CI ({SKILLS_PATH}): its paths-ignore filter "
        "matches every file this pull request changes, so merge-pr does not require it and "
        "roll-land does not wait for it"
    ) in result.stderr.splitlines(), result.stderr
    assert _sleeps(fixture) == [], "roll-land waited for a run that never starts"


def test_b_a_workflow_with_no_paths_filter_stays_required(tmp_path: Path) -> None:
    # No paths filter: CI runs on every pull request, so it stays required.
    # Its types list ready_for_review, so the READY trigger check passes and
    # this case still reaches the wait it was written for.
    fixture = _fixture(tmp_path)
    unfiltered = (
        "name: CI\non:\n  pull_request:\n"
        "    types: [opened, synchronize, reopened, ready_for_review]\n"
    )
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: unfiltered, SKILLS_PATH: SKILLS_FILTERED})
    result = _invoke(
        fixture,
        [{**_run(1622, READY_HEAD, workflow_id=40), "conclusion": "success"}],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    _not_certified_by(result, f"roll-land: workflow CI has no run on {READY_HEAD}")


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (
            "name: Skills CI\non:\n  pull_request:\n    paths-ignore: ['docs/?.md']\n",
            "paths-ignore pattern 'docs/?.md' is outside the paths-ignore grammar",
        ),
        (
            "name: Skills CI\non:\n  pull_request:\n    paths: ['**.md']\n",
            "path pattern '**.md' is outside the shared glob grammar",
        ),
        (
            "name: Skills CI\non:\n  pull_request:\n    paths: ['skills/**'\n",
            "not YAML the reader parses",
        ),
    ],
    ids=["paths-ignore", "outside-the-grammar", "unparseable"],
)
def test_c_an_unreadable_filter_refuses_by_the_readers_name_before_any_wait(
    tmp_path: Path, text: str, why: str
) -> None:
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: CI_FILTERED, SKILLS_PATH: text})
    result = _invoke(
        fixture,
        [_run(1631, READY_HEAD)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    line = _refused_before_any_wait(
        fixture, result, f"workflow_paths_unreadable: {SKILLS_PATH} ("
    )
    assert why in line, line


def _flagged(char: str) -> bool:
    """A character that can hide or forge an output line, judged apart from the helper's own predicate."""
    category = unicodedata.category(char)
    return (
        category.startswith("C")
        or category in ("Zl", "Zp")
        or len(("a" + char + "a").splitlines()) != 1
    )


def _assert_no_forged_line(result: subprocess.CompletedProcess[str]) -> None:
    """No raw flagged character but the newline ending a line, and no line starting MERGE-ASK."""
    for stream in (result.stdout, result.stderr):
        raw = sorted({char for char in stream if char != "\n" and _flagged(char)})
        assert raw == [], (raw, stream)
        for lines in (stream.splitlines(), stream.split("\n")):
            assert not [line for line in lines if line.startswith("MERGE-ASK")], lines


FORGED_ASK = "MERGE-ASK: owner/repo #42 head=%s run=1601 (CI)" % READY_HEAD


@pytest.mark.parametrize(
    "name",
    [
        '"Skills CI\\n%s"' % FORGED_ASK,
        '"Skills\\e[2J\\rCI"',
        '"Skills\\x7fCI"',
        '"Skills CI\\u2028%s"' % FORGED_ASK,
        '"Skills CI\\u2029%s"' % FORGED_ASK,
        '"Skills CI\\x85%s"' % FORGED_ASK,
        '"Skills CI\\x9b2J%s"' % FORGED_ASK,
        '"Skills CI\\u202e%s"' % FORGED_ASK,
        '"Skills CI\\u200b%s"' % FORGED_ASK,
        '"Skills CI\\x07%s"' % FORGED_ASK,
    ],
    ids=[
        "newline-in-name",
        "esc-and-cr-in-name",
        "del-in-name",
        "u2028-line-separator-in-name",
        "u2029-paragraph-separator-in-name",
        "u0085-next-line-in-name",
        "u009b-csi-in-name",
        "u202e-bidi-override-in-name",
        "u200b-zero-width-space-in-name",
        "bel-in-name",
    ],
)
def test_c_a_skipped_workflow_name_with_a_control_character_refuses_before_any_wait(
    tmp_path: Path, name: str
) -> None:
    # A skipped workflow's name is the pull request's own text. A newline, a
    # Unicode line or paragraph separator or NEL could forge a standalone
    # MERGE-ASK line for a reader that splits lines; an escape sequence, a
    # C1 CSI, a carriage return or a bidi override could hide roll-land's
    # lines. The helper refuses by name and prints no skip line.
    fixture = _fixture(tmp_path)
    text = (
        f"name: {name}\non:\n  pull_request:\n"
        "    types: [opened, synchronize, reopened, ready_for_review]\n"
        "    paths: ['skills/**', 'README.md']\n"
    )
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: CI_FILTERED, SKILLS_PATH: text})
    result = _invoke(
        fixture,
        [_run(1635, READY_HEAD)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    _refused_before_any_wait(
        fixture,
        result,
        f"roll_land_workflow_control_character: the workflow file {ascii(SKILLS_PATH)} "
        f"at {READY_HEAD}, which merge-pr does not require, has a name that contains a "
        "control or line-break character",
    )
    assert "roll-land: skipped:" not in result.stderr, result.stderr
    _assert_no_forged_line(result)


@pytest.mark.parametrize(
    "name", ["Tëst CI", "Tëst CI — 検査 ✓"], ids=["latin-diaeresis", "dash-cjk-check-mark"]
)
def test_b_a_skipped_workflow_name_in_plain_non_ascii_text_is_skipped_and_certifies(
    tmp_path: Path, name: str
) -> None:
    # Printable non-ASCII text holds no flagged character: the skip line
    # prints it and roll-land certifies on CI's run, as for an ASCII name.
    fixture = _fixture(tmp_path)
    text = (
        f"name: {name}\non:\n  pull_request:\n"
        "    types: [opened, synchronize, reopened, ready_for_review]\n"
        "    paths: ['skills/**', 'README.md']\n"
    )
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: CI_FILTERED, SKILLS_PATH: text})
    result = _invoke(
        fixture,
        [_run(1601, READY_HEAD)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=1601 (CI)" in result.stdout
    assert _skip_line(name, SKILLS_PATH) in result.stderr.splitlines(), result.stderr
    assert result.stderr.count("roll-land: skipped:") == 1, result.stderr


UNPARSEABLE_SKILLS = "name: Skills CI\non:\n  pull_request:\n    paths: ['skills/**'\n"


@pytest.mark.parametrize(
    ("path", "text"),
    [
        (".github/workflows/skills\nci.yml", SKILLS_FILTERED),
        (".github/workflows/skills\x1b[2J\rci.yml", SKILLS_FILTERED),
        (".github/workflows/skills\x1b[2Jci.yml", UNPARSEABLE_SKILLS),
        (".github/workflows/skills\u2028MERGE-ASK: forged.yml", UNPARSEABLE_SKILLS),
        (".github/workflows/skills\x1b[2J\u2028ci.yml", UNPARSEABLE_SKILLS),
    ],
    ids=[
        "newline-in-path",
        "esc-and-cr-in-path",
        "esc-in-path-malformed-yaml",
        "u2028-in-path-malformed-yaml",
        "esc-and-u2028-in-path-malformed-yaml",
    ],
)
def test_c_a_workflow_path_with_a_control_character_refuses_before_any_parse(
    tmp_path: Path, path: str, text: str
) -> None:
    # A workflow path is the pull request's own text, and the reader's own
    # refusals quote it. Every path at the head is checked before any file
    # is read or parsed, so malformed YAML behind a hostile path refuses by
    # this name, never as workflow_paths_unreadable with the path inside.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: CI_FILTERED, path: text})
    result = _invoke(
        fixture,
        [_run(1636, READY_HEAD)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    _refused_before_any_wait(
        fixture,
        result,
        f"roll_land_workflow_control_character: the workflow file {ascii(path)} at "
        f"{READY_HEAD} has a path that contains a control or line-break character",
    )
    assert "workflow_paths_unreadable" not in result.stdout + result.stderr
    assert "roll-land: skipped:" not in result.stderr, result.stderr
    _assert_no_forged_line(result)


def test_f_an_unreadable_changed_file_list_refuses_before_any_wait(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    fixture.env["GH_COMPARE_FAIL"] = "1"
    result = _invoke(fixture, [_run(1641, READY_HEAD)])

    _refused_before_any_wait(
        fixture,
        result,
        f"pr_files_unresolved: compare_unreadable: gh api {COMPARE_ENDPOINT} failed",
    )


def test_f_a_file_list_at_the_compare_cap_refuses_as_merge_pr_refuses(
    tmp_path: Path,
) -> None:
    # GitHub stops a comparison's file list at 300 files without saying so.
    fixture = _fixture(tmp_path)
    fixture.env["GH_COMPARE_FILES"] = json.dumps(
        [[f"scripts/f{number}.py", None] for number in range(300)]
    )
    result = _invoke(fixture, [_run(1642, READY_HEAD)])

    _refused_before_any_wait(
        fixture,
        result,
        "compare_files_capped: the comparison lists 300 files, its cap of 300",
    )


def test_f_a_file_list_short_of_changed_files_refuses_as_merge_pr_refuses(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    fixture.env["GH_CHANGED_FILES"] = "3"
    result = _invoke(fixture, [_run(1643, READY_HEAD)])

    _refused_before_any_wait(
        fixture,
        result,
        "pr_files_count_mismatch: gh listed 1 file(s), the pull request reports changedFiles=3",
    )


def test_f_a_failed_state_read_refuses_before_any_wait(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    fixture.env["GH_STATE_FAIL"] = "1"
    result = _invoke(fixture, [_run(1644, READY_HEAD)])

    _refused_before_any_wait(
        fixture, result, "pr_view_failed: gh api graphql exited 1: gh: graphql failed"
    )


def test_a_state_naming_another_head_refuses_before_any_wait(tmp_path: Path) -> None:
    # I1: the file list is the snapshot head's, never another head's.
    fixture = _fixture(tmp_path)
    fixture.env["GH_STATE_HEAD"] = LATER_HEAD
    result = _invoke(fixture, [_run(1645, READY_HEAD)])

    _refused_before_any_wait(
        fixture,
        result,
        f"roll_land_required_head_moved: the pull request's head is {LATER_HEAD}, not "
        f"the head {READY_HEAD} roll-land read before the flip",
    )


def test_a_worktree_whose_git_dir_git_cannot_name_refuses_before_any_wait(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    fixture.env["ROLL_LAND_GIT_DIR_FAIL"] = "1"
    result = _invoke(fixture, [_run(1646, READY_HEAD)])

    _refused_before_any_wait(
        fixture,
        result,
        "roll_land_required_git_dir_unreadable: git rev-parse --absolute-git-dir in "
        f"{fixture.job / 'worktree'} exited 128",
    )


def test_a_required_set_helper_that_prints_no_reason_refuses_by_name(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    script = _toolkit(tmp_path, "silent-toolkit", SCRIPT.read_text(encoding="utf-8"))
    helper = script.parent / "roll_land_required.py"
    helper.unlink()
    # The renderer imports this module's text boundary before the CLI runs.
    # Keep that boundary real; only the required-set invocation is silent.
    helper.write_text(
        (ROOT / "scripts" / "roll_land_required.py").read_text(encoding="utf-8").replace(
            "raise SystemExit(main(sys.argv[1:]))", "raise SystemExit(3)"
        ),
        encoding="utf-8",
    )
    result = _invoke(fixture, [_run(1647, READY_HEAD)], script=script)

    _refused_before_any_wait(
        fixture, result, "roll_land_required_failed: roll_land_required.py printed no reason"
    )


NO_REQUIRED = (
    "roll_land_no_required_workflow: merge-pr requires no workflow for this pull request "
    "at {head} (every workflow file at the head is skipped by its pull_request trigger or "
    "its paths filter), so roll-land has no run to certify"
)


def test_no_required_workflow_refuses_before_the_flip_and_any_verdict(
    tmp_path: Path,
) -> None:
    # Every workflow at the head is path-filtered and no PR file matches, so
    # merge-pr requires none. A bound green run after READY of CI, which the
    # selection does not require, is served throughout. With no required
    # workflow there is no run roll-land can certify, so the pre-flip
    # selection refuses: nothing posted, no flip, no verdict call, and no
    # skip line (the selection printed nothing but its refusal).
    fixture = _fixture(tmp_path)
    _filtered(fixture, [["docs/a.md", None]], {CI_PATH: CI_FILTERED})
    result = _invoke(fixture, [_bound(3201)])

    line = _refused_before_any_wait(fixture, result, "roll_land_no_required_workflow")
    assert line == "refuse: " + NO_REQUIRED.format(head=READY_HEAD) + NOTHING_POSTED, line
    assert "roll-land: skipped:" not in result.stderr, result.stderr
    assert _runs_reads(fixture) == 0, _calls(fixture)


def test_no_required_workflow_after_the_flip_is_not_certified_by_name(
    tmp_path: Path,
) -> None:
    # The pre-flip selection requires CI; the read right after the flip's
    # read-back lists only a docs file, so the recompute selects nothing. It
    # refuses by name, not as a set that moved, at once, with the
    # undo-then-reflip fix and no poll.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: CI_FILTERED})
    _state_steps(fixture, {}, {"files": [["docs/a.md", None]]})
    result = _invoke(fixture, [_bound(3202)])

    _not_certified_by(result, "roll-land: " + NO_REQUIRED.format(head=READY_HEAD))
    assert fixture.ready.exists()
    assert _state_reads(fixture) == 2
    assert _runs_reads(fixture) == 0, _calls(fixture)
    assert _sleeps(fixture) == []


@pytest.mark.parametrize(
    "argv",
    [
        ["owner/repo", "42", READY_HEAD],
        ["owner/repo", "42", READY_HEAD, "<worktree>", "extra"],
        ["ownerrepo", "42", READY_HEAD, "<worktree>"],
        ["owner/repo", "x42", READY_HEAD, "<worktree>"],
        ["owner/repo", "42", READY_HEAD.upper(), "<worktree>"],
        ["owner/repo", "42", READY_HEAD, "<absent>"],
    ],
    ids=["three", "five", "no-slash", "pr", "head", "worktree"],
)
def test_required_set_helper_refuses_malformed_arguments_by_name(
    tmp_path: Path, argv: list[str]
) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    argv = [
        str(worktree) if arg == "<worktree>" else str(tmp_path / "absent") if arg == "<absent>" else arg
        for arg in argv
    ]
    result = subprocess.run(
        [sys.executable, "-I", str(HELPER), *argv],
        text=True,
        capture_output=True,
        env={"PATH": "/nonexistent", "HOME": str(tmp_path)},
    )

    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert result.stdout == (
        "roll_land_required_usage: roll_land_required.py <owner/repo> <pr number> "
        "<head sha> <worktree>\n"
    )


# (d) Parity: on the same head and base, roll-land's required set is
# expected_workflows' result, on test_train_reader.py's x4 to x7 fixtures.
import test_train_reader as train_reader  # noqa: E402


def _parametrized(test) -> list:
    marks = [mark for mark in getattr(test, "pytestmark", []) if mark.name == "parametrize"]
    assert len(marks) == 1, test
    return list(marks[0].args[1])


_X_FILES = {**train_reader.UNFILTERED, **train_reader.FILTERED}
_X4_PATHS = [["skills/x/SKILL.md", "docs/a.md"], ["docs/a.md"], ["skills/x/y/z.py"], ["README.md"]]
PARITY_CASES = (
    [
        pytest.param(_X_FILES, paths, "main", id=f"x4-{number}")
        for number, paths in enumerate(_X4_PATHS)
    ]
    + [
        pytest.param(
            {**train_reader.UNFILTERED, CI_PATH: text}, ["docs/a.md"], "main", id=f"x5-{number}"
        )
        for number, (text, _why) in enumerate(
            _parametrized(train_reader.test_x5_a_workflow_the_reader_cannot_read_exactly_refuses)
        )
    ]
    + [
        pytest.param(
            {**train_reader.UNFILTERED, CI_PATH: train_reader.filtered_ci(trigger)},
            ["docs/a.md"],
            base,
            id=f"x6-{number}",
        )
        for number, (trigger, base, _selected) in enumerate(
            _parametrized(train_reader.test_x6_branch_and_type_filters_select_for_the_base)
        )
    ]
    + [
        pytest.param(
            {**train_reader.UNFILTERED, CI_PATH: train_reader.filtered_ci(trigger)},
            ["docs/a.md"],
            "main",
            id=f"x7-{number}",
        )
        for number, (trigger, _why) in enumerate(
            _parametrized(train_reader.test_x7_an_unreadable_branch_or_type_filter_refuses)
        )
    ]
)


@pytest.fixture
def required_modules(tmp_path: Path):
    """(roll_land_required.py, review_receipts.py), each loaded without bytecode."""
    scripts = receipt_rig.make(tmp_path)
    loaded = []
    for name, path in (
        ("roll_land_required_under_test", HELPER),
        ("review_receipts_for_roll_land", scripts / "review_receipts.py"),
    ):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec.loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = previous
        loaded.append(module)
    return tuple(loaded)


def test_main_prints_a_refusal_with_flagged_characters_as_one_escaped_line(
    required_modules, monkeypatch, capsys
) -> None:
    # A refusal raised inside review_receipts.py can quote pull request text
    # (a workflow path, a name). main renders every refusal so no raw control
    # or line-break character reaches the operator's screen: each flagged
    # character prints as ascii() escapes it, on one line.
    helper, _reader = required_modules
    forged = "workflow_paths_unreadable: x\x1b[2J y\r z\u2028" + FORGED_ASK

    def refusing(reader, argv):
        reader.refuse(forged)

    monkeypatch.setattr(helper, "required", refusing)
    assert helper.main([]) == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == (
        "workflow_paths_unreadable: x\\x1b[2J y\\r z\\u2028" + FORGED_ASK + "\n"
    ), captured.out
    assert len(captured.out.splitlines()) == 1, captured.out
    assert len(captured.out.split("\n")) == 2, captured.out
    assert [char for char in captured.out[:-1] if _flagged(char)] == [], captured.out


@pytest.mark.parametrize(("files", "paths", "base"), PARITY_CASES)
def test_d_the_required_set_is_expected_workflows_result(
    tmp_path: Path, required_modules, files: dict, paths: list, base: str
) -> None:
    helper, reader = required_modules
    git_dir, head = train_reader.workflow_repo(tmp_path, files)

    def outcome(read):
        try:
            return ("required", read())
        except reader.Refusal as refusal:
            return ("refused", str(refusal))

    expected = outcome(lambda: sorted(reader.expected_workflows(str(git_dir), head, paths, base)))
    got = outcome(lambda: helper.required_paths(reader, str(git_dir), head, paths, base))
    assert got == expected


# Output boundary. Text a pull request, GitHub or a row file supplies never
# reaches roll-land's stdout, stderr or cleanup.log raw: every line
# roll_land_required.py prints goes through refusal_line (the reader's
# stderr while it judges among them), every bash refusal and reason line
# through render_lines, and cleanup.log escapes each flagged character, all
# with roll_land_required.py's is_flagged and refusal_line. A MERGE-ASK line
# is built only from validated fields. These tests judge flagged characters
# with this file's own _flagged, apart from the helper's predicate.
import concurrent.futures  # noqa: E402

FORGED_HEAD = "d" * 40
# One payload per kind of hiding or forging: a newline, a Unicode line
# separator and NEL each before a forged MERGE-ASK line with a 40-hex head,
# an erase-line escape, a carriage return and a bidi override. The second
# holds no ASCII control at all, so an ASCII-only check passes it.
WALK_PAYLOADS = {
    "mixed": (
        "\nMERGE-ASK: owner/repo #99 head=%s run=1601 (CI)\x1b[2K\r"
        "\x85MERGE-ASK: owner/repo #99 head=%s run=1602 (CI)\u2028"
        "MERGE-ASK: owner/repo #99 head=%s run=1603 (CI)\u202e" % ((FORGED_HEAD,) * 3)
    ),
    "unicode-only": (
        "\u2028MERGE-ASK: owner/repo #99 head=%s run=1601 (CI)\x85"
        "MERGE-ASK: owner/repo #99 head=%s run=1602 (CI)\u202e" % ((FORGED_HEAD,) * 2)
    ),
}
# The MERGE-ASK grammar: the repository, the PR number, a 40 lowercase hex
# head, a positive run id and a workflow name with no control character.
STRICT_ASK = re.compile(
    r"MERGE-ASK: owner/repo #42 head=[0-9a-f]{40} run=[1-9][0-9]* \([^\x00-\x1f\x7f]+\)"
)


def _stream_problems(name: str, data: bytes, expected_asks: list[str]) -> list[str]:
    """Why one raw output stream breaks the output boundary, if it does."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        return [f"{name}: not UTF-8: {error}"]
    problems = []
    raw = sorted({char for char in text if char != "\n" and _flagged(char)})
    if raw:
        problems.append(f"{name}: raw flagged characters {raw!r} in {text!r}")
    asks = [line for line in text.splitlines() if line.startswith("MERGE-ASK:")]
    bad = [line for line in asks if not STRICT_ASK.fullmatch(line)]
    if bad:
        problems.append(f"{name}: MERGE-ASK lines outside the grammar: {bad!r}")
    if asks != expected_asks:
        problems.append(f"{name}: MERGE-ASK lines {asks!r}, expected {expected_asks!r}")
    return problems


# A gh in front of the fixture's gh shim. It runs the shim, then for the
# reads roll-land makes of GitHub (the PR views, the PR state, the compare
# file list, the workflow catalog, the run history, the timeline and a run's
# jobs) it records every string leaf of the JSON (WALK_RECORD), or appends
# WALK_PAYLOAD to the one leaf WALK_TARGET names, in every read of that kind,
# and notes each substitution in WALK_APPLIED. It writes the kind of every
# such read that succeeds to WALK_KINDS, in order.
WALK_GH = r"""#!/usr/bin/env python3
import json
import os
import subprocess
import sys

args = sys.argv[1:]
result = subprocess.run([os.environ["WALK_INNER_GH"], *args], capture_output=True)
sys.stderr.buffer.write(result.stderr)


def kind_of(args):
    joined = " ".join(args)
    if args[:2] == ["pr", "view"] and "--jq" not in args and "--json" in args:
        fields = args[args.index("--json") + 1]
        # The PR body is read by the public-optics check, outside this walk;
        # the review-block poster reads only isDraft, which GitHub answers
        # with a bool (the shim adds fields gh would not return).
        return None if fields in ("body", "isDraft") else "pr view " + fields
    if args[:2] == ["api", "graphql"]:
        return "graphql" if "changedFiles" in joined else "identity"
    if args[:2] == ["api", "--jq"] and "/compare/" in joined:
        return "compare"
    if args[:1] == ["api"]:
        if "/jobs?" in joined:
            return "jobs"
        for part in ("actions/runs", "/timeline", "pulls?head="):
            if part in joined:
                return part
    return None


def leaves(value, path):
    if isinstance(value, str):
        yield path
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from leaves(item, path + [index])
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from leaves(item, path + [key])


out = result.stdout
kind = kind_of(args)
if kind is not None and result.returncode == 0:
    with open(os.environ["WALK_KINDS"], "a", encoding="utf-8") as handle:
        handle.write(kind + "\n")
    docs = [json.loads(line) for line in out.decode("utf-8").splitlines() if line.strip()]
    record = os.environ.get("WALK_RECORD")
    if record:
        with open(record, "a", encoding="utf-8") as handle:
            for path in leaves(docs, []):
                handle.write(json.dumps([kind, path]) + "\n")
    target = os.environ.get("WALK_TARGET")
    if target:
        target_kind, target_path = json.loads(target)
        if target_kind == kind:
            node = docs
            try:
                for step in target_path[:-1]:
                    node = node[step]
                leaf = node[target_path[-1]]
            except (IndexError, KeyError, TypeError):
                leaf = None
            if isinstance(leaf, str):
                node[target_path[-1]] = leaf + os.environ["WALK_PAYLOAD"]
                with open(os.environ["WALK_APPLIED"], "a", encoding="utf-8") as handle:
                    handle.write(kind + "\n")
                out = "".join(json.dumps(doc, ensure_ascii=False) + "\n" for doc in docs).encode("utf-8")
sys.stdout.buffer.write(out)
raise SystemExit(result.returncode)
"""

# The walk's runs: the bound green CI run it certifies, a cheap-tier run
# created before READY (its long job skipped, so it neither certifies nor
# refuses, and a payload that unbinds the certifying run leaves nothing to
# certify), and a Skills CI pair QX14's supersession reads: a cancelled first
# attempt and the later success that supersedes it, whose path the reader's
# SUPERSEDED_NOTE prints on stderr.
WALK_RUNS = [
    _run(1701, READY_HEAD),
    _run(1700, READY_HEAD, created_at=BEFORE_READY_AT),
    {
        **_run(1702, READY_HEAD, workflow_id=40, created_at="2026-10-10T14:00:02Z"),
        "conclusion": "cancelled",
        "updated_at": "2026-10-10T14:10:00Z",
    },
    _run(1703, READY_HEAD, workflow_id=40, created_at="2026-10-10T14:05:00Z"),
]
WALK_JOBS = {
    1701: [
        {"name": "skills test suites", "conclusion": "success"},
        {"name": "lint", "conclusion": "success"},
    ],
    1700: [
        {"name": "skills test suites", "conclusion": "skipped"},
        {"name": "lint", "conclusion": "success"},
    ],
}
WALK_TIMELINE = [
    {"event": "convert_to_draft", "created_at": "2026-10-10T12:00:00Z"},
    {"event": "ready_for_review", "created_at": READY_AT},
]
WALK_TEXTS = {CI_PATH: CI_FILTERED, SKILLS_PATH: SKILLS_FILTERED}
# The walk's one leaf that two runs share: the path of the superseded Skills
# CI pair (both runs carry it, or the cancelled run is judged instead).
SUPERSEDED_PATH_LEAF = ("superseded path", SKILLS_PATH)
WALK_CLEAN_ASKS = [f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=1701 (CI)"]


def _yaml_named(text: str, name: str) -> str:
    """`text` with its `name:` line set to `name`, written as a double-quoted scalar."""
    lines = text.split("\n")
    assert lines[0].startswith("name: "), text
    return "\n".join(["name: " + json.dumps(name)] + lines[1:])


def _git_leaves() -> list[tuple[str, object]]:
    """The string leaves the gh leaf walk cannot reach: workflow paths and names at the head, and the superseded path."""
    found: list[tuple[str, object]] = []
    for path in WALK_TEXTS:
        found.append(("workflow path", path))
        found.append(("workflow name", path))
    found.append(SUPERSEDED_PATH_LEAF)
    return found


def _walk_run(
    root: Path, *, gh_target: list | None = None, git_target=None, payload: str = "",
    record: Path | None = None,
) -> tuple[int, bytes, bytes, bytes, bool, list[str]]:
    """One certifying roll-land run with at most one leaf changed.

    (rc, stdout, stderr, cleanup.log, applied, the kind of each gh read the
    walk gh classified, in order).
    """
    root.mkdir()
    fixture = _fixture(root)
    texts = dict(WALK_TEXTS)
    runs = [dict(run) for run in WALK_RUNS]
    applied = gh_target is None
    if git_target is not None:
        kind, where = git_target
        if kind == "workflow path":
            # Inside the name, before the suffix: the file is still a
            # workflow GitHub reads (a path that no longer ends .yml is not).
            stem, suffix = where.rsplit(".", 1)
            texts[stem + payload + "." + suffix] = texts.pop(where)
        elif kind == "workflow name":
            title = texts[where].split("\n", 1)[0][len("name: "):]
            texts[where] = _yaml_named(texts[where], title + payload)
        else:
            for run in runs:
                if run["id"] in (1702, 1703):
                    run["path"] = where + payload
        applied = True
    _filtered(fixture, REVIEW_ONLY, texts)
    walk_bin = root / "walk-bin"
    walk_bin.mkdir()
    gh = walk_bin / "gh"
    gh.write_text(WALK_GH, encoding="utf-8")
    gh.chmod(0o755)
    applied_log = root / "walk-applied"
    kinds_log = root / "walk-kinds"
    env = fixture.env.copy()
    env.update(
        PATH=f"{walk_bin}{os.pathsep}{env['PATH']}",
        WALK_INNER_GH=str(root / "bin" / "gh"),
        WALK_APPLIED=str(applied_log),
        WALK_KINDS=str(kinds_log),
        WALK_PAYLOAD=payload,
        GH_RUNS=json.dumps(runs),
        GH_MERGE_STATE="CLEAN",
        GH_WORKFLOWS=json.dumps([CI_WORKFLOW, SKILLS_WORKFLOW]),
        GH_RUN_JOBS=json.dumps({str(run): jobs for run, jobs in WALK_JOBS.items()}),
        GH_TIMELINE=json.dumps(WALK_TIMELINE),
    )
    if gh_target is not None:
        env["WALK_TARGET"] = json.dumps(gh_target)
    if record is not None:
        env["WALK_RECORD"] = str(record)
    result = _bash_run(
        [
            "bash", str(fixture.script), "--ci-wait-min", "1",
            "--scratch", str(fixture.scratch), "--repo", "owner/repo", "READY",
        ],
        env,
        root,
        capture_output=True,
        timeout=180,
    )
    log = fixture.scratch / "cleanup.log"
    if gh_target is not None:
        applied = applied_log.exists()
    return (
        result.returncode,
        result.stdout,
        result.stderr,
        log.read_bytes() if log.exists() else b"",
        applied,
        kinds_log.read_text(encoding="utf-8").splitlines() if kinds_log.exists() else [],
    )


def _stream_checks(label: str, outcome: tuple) -> list[str]:
    """The output-boundary problems of one walk run, whatever its leaf."""
    rc, out, err, log = outcome[:4]
    problems = _stream_problems("stdout", out, WALK_CLEAN_ASKS if rc == 0 else [])
    problems += _stream_problems("stderr", err, [])
    problems += _stream_problems("cleanup.log", log, [])
    return [f"{label} (rc={rc}): {problem}" for problem in problems]


def _walk_problems(label: str, outcome: tuple) -> list[str]:
    rc, _out, err, _log, applied = outcome[:5]
    problems = []
    if not applied:
        problems.append(
            f"{label} (rc={rc}): the leaf was never served; stderr tail: {err[-600:]!r}"
        )
    return problems + _stream_checks(label, outcome)


# How many runs the walk gives a gh leaf whose runs end before reading it.
WALK_ATTEMPTS = 3


def _ended_before_its_read(outcome: tuple, gh_target: list | None) -> bool:
    """Whether a gh-target walk run ended, unserved, before any read of its leaf's kind.

    The walk gh changes reads of the target's kind only, so until the first
    read of that kind the run reads exactly what the clean run read, and the
    clean run certified. A run that exits non-zero before that read was
    stopped by something the payload never reached.
    """
    rc, applied, kinds = outcome[0], outcome[4], outcome[5]
    return gh_target is not None and not applied and rc != 0 and gh_target[0] not in kinds


def test_a_field_walk_no_stub_string_hides_or_forges_a_line(tmp_path: Path) -> None:
    # The clean run certifies with one MERGE-ASK line, skips Skills CI by its
    # paths filter, and the reader names the superseded cancelled run on
    # stderr (re-printed through refusal_line). Then every string leaf of
    # every gh read roll-land and its verdict make, every workflow path and
    # name at the head, and the superseded run's path, one at a time, carries
    # each payload.
    record = tmp_path / "leaves.jsonl"
    clean = _walk_run(tmp_path / "clean", record=record)
    assert clean[0] == 0, clean
    assert clean[1].decode("utf-8").splitlines() == WALK_CLEAN_ASKS, clean
    assert b"roll-land: skipped: workflow Skills CI" in clean[2], clean
    assert (
        b"superseded: workflow run 1702 (cancelled) is not judged: run 1703, a later "
        b"success of .github/workflows/skills-ci.yml on " + READY_HEAD.encode()
    ) in clean[2], clean
    assert _walk_problems("clean", clean) == []

    gh_leaves = []
    for line in record.read_text(encoding="utf-8").splitlines():
        leaf = json.loads(line)
        if leaf not in gh_leaves:
            gh_leaves.append(leaf)
    kinds = {kind for kind, _ in gh_leaves}
    assert kinds == {
        "pr view isDraft,headRefOid,headRefName",
        "pr view state,isDraft,headRefOid,headRefName,url,mergeStateStatus",
        "graphql", "identity", "compare", "actions/runs", "jobs", "pulls?head=",
    }, kinds
    cases = [
        (f"{payload}:gh:{kind}:{path}", {"gh_target": [kind, path], "payload": text})
        for payload, text in WALK_PAYLOADS.items()
        for kind, path in gh_leaves
    ] + [
        (f"{payload}:git:{kind}:{where}", {"git_target": (kind, where), "payload": text})
        for payload, text in WALK_PAYLOADS.items()
        for kind, where in _git_leaves()
    ]
    leaf_count = len(gh_leaves) + len(_git_leaves())
    print(f"field walk: {leaf_count} leaves ({len(gh_leaves)} gh, {len(_git_leaves())} git), "
          f"{len(cases)} runs over {len(WALK_PAYLOADS)} payloads")
    assert leaf_count >= 40, leaf_count

    # The rule for a leaf that was never served. A run whose leaf is a gh
    # read's and that exits non-zero before any read of that kind
    # (_ended_before_its_read) stopped on reads identical to the clean
    # run's, so the payload cannot have stopped it: its output streams are
    # still checked, its stderr is reported as a warning, and the case runs
    # again, at most WALK_ATTEMPTS runs in all. The leaf counts only once a
    # run serves it. Any other unserved leaf (its kind was read but the leaf
    # was not in it, or the run exited 0 without reading it) is a problem at
    # once, and so is a leaf still unserved after WALK_ATTEMPTS runs.
    def walk(numbered):
        number, (label, kwargs) = numbered
        problems = []
        for attempt in range(WALK_ATTEMPTS):
            outcome = _walk_run(tmp_path / f"leaf-{number}-{attempt}", **kwargs)
            if (
                attempt == WALK_ATTEMPTS - 1
                or not _ended_before_its_read(outcome, kwargs.get("gh_target"))
            ):
                break
            problems += _stream_checks(label, outcome)
            warnings.warn(
                f"field walk: {label}: run {attempt + 1} exited {outcome[0]} before its first "
                f"{kwargs['gh_target'][0]} read, so the leaf was not served; stderr tail: "
                f"{outcome[2][-600:]!r}"
            )
        return problems + _walk_problems(label, outcome)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        problems = [problem for found in pool.map(walk, enumerate(cases)) for problem in found]
    assert problems == [], "\n".join(problems)


@pytest.mark.parametrize(
    ("rc", "applied", "kinds", "target", "rerun"),
    [
        (2, False, ["graphql", "compare"], ["actions/runs", [0]], True),
        (2, False, ["graphql", "actions/runs"], ["actions/runs", [0]], False),
        (0, False, ["graphql"], ["actions/runs", [0]], False),
        (2, True, ["actions/runs"], ["actions/runs", [0]], False),
        (2, False, [], None, False),
    ],
    ids=["ended-before-the-read", "kind-read-leaf-absent", "exit-0-unread", "served", "git-leaf"],
)
def test_the_walk_reruns_only_a_run_that_ended_before_its_leafs_read(
    rc: int, applied: bool, kinds: list, target, rerun: bool
) -> None:
    # The field walk's rule: only a gh leaf's run that exits non-zero, never
    # having read the leaf's kind, is run again; every other unserved leaf is
    # a problem at once.
    outcome = (rc, b"", b"", b"", applied, kinds)
    assert _ended_before_its_read(outcome, target) is rerun


def test_g_the_superseded_runs_path_reaches_stderr_only_escaped(tmp_path: Path) -> None:
    # The reader writes the superseded run's path, GitHub text, to stderr;
    # roll_land_required.py captures it and prints it again through
    # refusal_line, one line per write, so the payload never splits or forges
    # a line, and the run still certifies.
    outcome = _walk_run(
        tmp_path / "superseded",
        git_target=SUPERSEDED_PATH_LEAF,
        payload=WALK_PAYLOADS["mixed"],
    )
    assert outcome[0] == 0, outcome
    assert b"superseded: workflow run 1702 (cancelled) is not judged" in outcome[2], outcome
    assert b".github/workflows/skills-ci.yml\\nMERGE-ASK: owner/repo #99" in outcome[2], outcome
    assert _walk_problems("superseded path", outcome) == []


@pytest.mark.parametrize(
    "suffix",
    [
        "\u2028" + FORGED_ASK,
        "\u2029" + FORGED_ASK,
        "\x85" + FORGED_ASK,
        "\u202e",
        "\u200b",
        "\n" + FORGED_ASK,
        "\x1b[2K\r",
    ],
    ids=["u2028", "u2029", "u0085", "u202e", "u200b", "newline", "esc-cr"],
)
def test_a_required_workflow_name_with_a_flagged_character_refuses_by_name(
    tmp_path: Path, suffix: str
) -> None:
    # The required workflow's name, from its `name:` at the head, reaches
    # the MERGE-ASK line. One holding a Unicode line break, a bidi override,
    # a zero-width character or an ASCII control refuses by name before any
    # row prints.
    fixture = _fixture(tmp_path)
    result = _invoke(
        fixture,
        [_run(1901, READY_HEAD)],
        workflows=[{**CI_WORKFLOW, "name": "CI" + suffix}],
    )

    _not_certified_by(
        result,
        "roll-land: roll_land_workflow_control_character: the workflow file "
        f"{ascii(CI_PATH)} at {READY_HEAD}, which merge-pr requires, has a name that "
        "contains a control or line-break character",
    )
    _assert_no_forged_line(result)


@pytest.mark.parametrize("conclusion", ["failure", "skipped"])
def test_a_job_name_and_conclusion_with_flagged_characters_print_escaped(
    tmp_path: Path, conclusion: str
) -> None:
    # A job name and a conclusion are API text the verdict's reason quotes
    # when it refuses a run; each flagged character prints as its escape.
    fixture = _fixture(tmp_path)
    name = "skills test suites\u2028" + FORGED_ASK + "\x1b[2K\r"
    shown = conclusion if conclusion == "skipped" else conclusion + "\u2028" + FORGED_ASK
    result = _invoke(
        fixture,
        [_run(1902, READY_HEAD)],
        run_jobs={1902: [{"name": name, "conclusion": shown}]},
    )

    assert result.returncode == 7, result.stdout + result.stderr
    escaped = "skills test suites\\u2028" + FORGED_ASK + "\\x1b[2K\\r"
    assert f"roll-land: run 1902 (CI) job {escaped} conclusion=" in result.stderr, result.stderr
    _assert_no_forged_line(result)
    assert _cleanup_entries(fixture)


@pytest.mark.parametrize(
    "name", ["Tëst CI", "Tëst CI — 検査 ✓"], ids=["latin-diaeresis", "dash-cjk-check-mark"]
)
def test_c_a_plain_non_ascii_workflow_and_job_name_still_certifies(
    tmp_path: Path, name: str
) -> None:
    # Printable non-ASCII text holds no flagged character: a workflow and a
    # job named in it certify, and the MERGE-ASK line names the workflow.
    fixture = _fixture(tmp_path)
    result = _invoke(
        fixture,
        [_run(1903, READY_HEAD)],
        workflows=[{**CI_WORKFLOW, "name": name}],
        run_jobs={1903: [{"name": name + " test suites", "conclusion": "success"}]},
    )

    ask = f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=1903 ({name})"
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [ask]
    assert STRICT_ASK.fullmatch(ask)
    # The merge-pr line names no workflow: the name changes nothing in it.
    assert _cleanup_entries(fixture) == [ask, _merge_line(fixture)]


HOSTILE_PR = "42\u2028MERGE-ASK:\x1b[2K\x85\u202e"


def _stub_facts_answer(script: Path) -> None:
    """The mirror beside `script` answers the item-facts read with a line that passes."""
    helper = script.parent / "row-item.sh"
    helper.unlink()
    helper.write_text(
        "#!/usr/bin/env bash\nprintf '%s\\n' 'facts item=READY builder=1 builder_malformed=0 "
        "decided=0 decisions_none=1 pr_links=1 pr_match=1'\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)


def test_exit_7_and_cleanup_log_escape_a_flagged_pr_number(tmp_path: Path) -> None:
    # pr-number.txt is a row file. Its text reaches exit_7's reason line and
    # cleanup.log; neither carries a raw flagged character.
    fixture = _rerun_fixture(tmp_path)
    (fixture.job / "pr-number.txt").write_text(HOSTILE_PR + "\n", encoding="utf-8")
    # The item-facts read refuses a URL built from this number before any
    # GitHub read; it answers here so the run reaches the line under test.
    _stub_facts_answer(fixture.script)
    result = _invoke(fixture, [_run(1904, READY_HEAD)])

    assert result.returncode == 7, result.stdout + result.stderr
    escaped = "42\\u2028MERGE-ASK:\\x1b[2K\\x85\\u202e"
    assert f"roll-land: roll_land_rerun_requires_reflip: PR {escaped} is already ready" in (
        result.stderr
    ), result.stderr
    _assert_no_forged_line(result)
    log = (fixture.scratch / "cleanup.log").read_bytes()
    assert _stream_problems("cleanup.log", log, []) == []
    assert ("PR " + escaped + " is already ready").encode() in log, log


def test_a_renderer_that_cannot_load_prints_only_printable_ascii(tmp_path: Path) -> None:
    # If roll_land_required.py cannot be loaded, the renderer still prints
    # nothing raw: every byte other than printable ASCII and the newline
    # prints as `?`.
    fixture = _rerun_fixture(tmp_path)
    script = _toolkit(tmp_path, "broken-toolkit", SCRIPT.read_text(encoding="utf-8"))
    helper = script.parent / "roll_land_required.py"
    helper.unlink()
    helper.write_text("raise SystemExit(3)\n", encoding="utf-8")
    (fixture.job / "pr-number.txt").write_text(HOSTILE_PR + "\n", encoding="utf-8")
    _stub_facts_answer(script)
    result = _invoke(fixture, [_run(1905, READY_HEAD)], script=script)

    assert result.returncode == 7, result.stdout + result.stderr
    assert "roll-land: roll_land_rerun_requires_reflip: PR 42???MERGE-ASK:?[2K????? is" in (
        result.stderr
    ), result.stderr
    _assert_no_forged_line(result)


def test_main_prints_an_uncaught_exception_as_one_escaped_line(
    required_modules, monkeypatch, capsys
) -> None:
    # An exception that is not a refusal (a YAML load that fails, a reader
    # that cannot be loaded) prints one rendered line and exits 2, never a
    # traceback.
    helper, _reader = required_modules

    def failing(reader, argv):
        raise ValueError("x\x1b[2J y\r z\u2028" + FORGED_ASK)

    monkeypatch.setattr(helper, "required", failing)
    assert helper.main([]) == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == (
        "roll_land_required_failed: ValueError: x\\x1b[2J y\\r z\\u2028" + FORGED_ASK + "\n"
    ), captured.out


# --- The required set, bound to its output (design pass 2, fix round 6) ---
#
# roll-land waits on and certifies exactly the set merge-pr.sh requires,
# with no workflow catalog: the verdict needs a bound run after READY for
# every required path. A base that is not the default branch refuses
# pr_base_not_default; and the set is computed again after the flip's
# read-back (before the wait) and inside every verdict call (each poll,
# then the final call before the MERGE-ASK), refusing
# roll_land_required_set_moved unless it equals the waited set. The gh
# shim's GH_STATE_STEPS serves one PR state per read: read 1 before the
# flip, read 2 after the read-back, read 3 in poll 1's verdict call, read
# 4 in the final call when poll 1 is green.

RELEASE_PATH = ".github/workflows/release-ci.yml"
RELEASE_WORKFLOW = {"id": 50, "name": "Release CI", "state": "active", "path": RELEASE_PATH}
# A workflow whose branches filter admits only a pull request based on release.
RELEASE_ONLY = "name: Release CI\non:\n  pull_request:\n    branches: [release]\n"
SKILLS_FILE = ["skills/x/SKILL.md", None]
CI_ONLY_SET = json.dumps([CI_PATH])
BOTH_SET = json.dumps([CI_PATH, SKILLS_PATH])
BASE_NOT_DEFAULT = (
    "pr_base_not_default: baseRefName=release, the repository's default branch is "
    "main; retarget the pull request to main"
)


def _state_steps(fixture: Fixture, *steps: dict) -> None:
    """Serve one PR state step per read of the PR state, the last repeating."""
    fixture.env["GH_STATE_STEPS"] = json.dumps(list(steps))


def _state_reads(fixture: Fixture) -> int:
    """How many times roll_land_required.py read the PR state."""
    count = Path(fixture.env["GH_STATE_COUNT"])
    return int(count.read_text(encoding="utf-8")) if count.exists() else 0


def _set_moved(now: str, waited: str) -> str:
    return (
        "roll-land: roll_land_required_set_moved: the workflows merge-pr requires for "
        f"this pull request are now {now}, not the {waited} roll-land waited for; "
        "nothing is certified"
    )


def _not_certified_by(result: subprocess.CompletedProcess[str], line: str) -> None:
    """Exit 7 after the flip, with `line` on stderr, the reflip fix, and no MERGE-ASK."""
    assert result.returncode == 7, (result.returncode, result.stdout, result.stderr)
    assert line in result.stderr.splitlines(), result.stderr
    assert NOT_CERTIFIED in result.stderr
    assert "MERGE-ASK:" not in result.stdout


def test_k_a_required_workflow_with_no_run_never_certifies(tmp_path: Path) -> None:
    # A skills file changed, so merge-pr requires CI and Skills CI; only CI
    # has a bound green run. Every required path stays in the verdict, so it
    # is not_yet until the bound and then refuses naming Skills CI's missing
    # run; nothing is certified on CI alone.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY + [SKILLS_FILE])
    result = _invoke(
        fixture, [_run(2101, READY_HEAD)], workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    _not_certified_by(
        result, f"roll-land: workflow Skills CI has no run on {READY_HEAD}"
    )
    assert STILL_PENDING.format(head=READY_HEAD, minutes=1) in result.stderr
    assert _sleeps(fixture) == ["30", "30"], _sleeps(fixture)


def _oracle_pull_request_types(text: str) -> tuple:
    """(on.pull_request types, whether they are GitHub's default), read from the text here.

    The test's own reading, never the helper's: GitHub's default types are
    opened, synchronize and reopened, used when `on` is an event name or a
    list, when `pull_request` is null, and when it has no `types` key.
    """
    import yaml

    doc = yaml.safe_load(text)
    on = doc[True] if True in doc else doc["on"]
    default = ["opened", "synchronize", "reopened"]
    if isinstance(on, (str, list)):
        return default, True
    trigger = on["pull_request"]
    if trigger is None or "types" not in trigger:
        return default, True
    return list(trigger["types"]), False


def _parity_catalog(files: dict) -> list:
    """One active catalog entry per workflow file, named by its `name:` line."""
    catalog = []
    for number, path in enumerate(sorted(files)):
        if not path.endswith((".yml", ".yaml")):
            continue
        first = files[path].split("\n", 1)[0]
        name = first[len("name: "):] if first.startswith("name: ") else path
        catalog.append({"id": 300 + number, "name": name, "state": "active", "path": path})
    return catalog


@pytest.mark.parametrize(("files", "paths", "base"), PARITY_CASES)
def test_d_roll_land_waits_on_and_certifies_exactly_expected_workflows(
    tmp_path: Path, required_modules, files: dict, paths: list, base: str
) -> None:
    # The set roll-land certifies, read from its MERGE-ASK lines, is
    # expected_workflows' set for the same head, files and base; where the
    # reader refuses, roll-land refuses with its line before anything is
    # posted. Every catalog workflow has a green run (completed with
    # conclusion success, as merge-pr judges every post-READY run), so only
    # roll-land's own set decides which ones are asked.
    helper, reader = required_modules
    git_dir, head = train_reader.workflow_repo(tmp_path, files)
    try:
        expected = sorted(reader.expected_workflows(str(git_dir), head, paths, base))
        refusal = None
    except reader.Refusal as error:
        expected, refusal = None, str(error)
    root = tmp_path / "roll"
    root.mkdir()
    fixture = _fixture(root)
    catalog = _parity_catalog(files)
    _filtered(fixture, [[path, None] for path in paths], files)
    _state_steps(fixture, {"base": base, "default": base})
    run_paths = {}
    runs = []
    for number, entry in enumerate(catalog):
        run_paths[str(4000 + number)] = entry["path"]
        runs.append({**_run(4000 + number, READY_HEAD, workflow_id=entry["id"]), "conclusion": "success"})
    result = _invoke(
        fixture,
        runs,
        workflows=catalog,
        head_files={READY_HEAD: [entry["path"] for entry in catalog]},
    )

    if refusal is not None:
        _refused_before_any_wait(fixture, result, helper.refusal_line(refusal))
        return
    # The READY trigger: the flip starts no run of a required workflow whose
    # pull_request types lack ready_for_review, so roll-land refuses the
    # first such path in sorted order, before anything is posted.
    for path in expected:
        types, default = _oracle_pull_request_types(files[path])
        if "ready_for_review" not in types:
            named = ",".join(types) + (" (default)" if default else "")
            line = _refused_before_any_wait(fixture, result, "roll_land_ready_not_triggered")
            assert line == "refuse: " + _not_triggered(path, named) + NOTHING_POSTED, line
            return
    assert result.returncode == 0, result.stdout + result.stderr
    asks = result.stdout.splitlines()
    assert all(STRICT_ASK.fullmatch(ask) for ask in asks), asks
    certified = sorted(
        run_paths[re.search(r" run=([0-9]+) ", ask).group(1)] for ask in asks
    )
    assert certified == expected, (certified, expected)


@pytest.mark.parametrize(
    "read",
    [1, 2, 3, 4],
    ids=["before-the-flip", "after-the-read-back", "at-a-poll", "at-certification"],
)
def test_l_a_base_retargeted_off_the_default_branch_refuses_pr_base_not_default(
    tmp_path: Path, read: int
) -> None:
    # Release CI's branches filter admits only a release base, so a retarget
    # to release would change the set. merge-pr refuses any base other than
    # the default branch (state_gate), and so does roll-land, at each read:
    # read 1 before the flip, read 2 after the read-back, read 3 in the first
    # poll's verdict call (the retarget stays, so every retry reads it), read
    # 4 in the final verdict call.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: CI_FILTERED, RELEASE_PATH: RELEASE_ONLY})
    steps = [{"base": "main"}] * 4
    steps[read - 1] = {"base": "release"}
    if read == 3:
        steps = steps[:3]
    _state_steps(fixture, *steps)
    result = _invoke(
        fixture,
        [_run(2201, READY_HEAD), {**_run(2202, READY_HEAD, workflow_id=50), "conclusion": "success"}],
        workflows=[CI_WORKFLOW, RELEASE_WORKFLOW],
        head_files={READY_HEAD: [CI_PATH, RELEASE_PATH]},
    )

    if read == 1:
        _refused_before_any_wait(fixture, result, BASE_NOT_DEFAULT)
        return
    _not_certified_by(result, "roll-land: " + BASE_NOT_DEFAULT)
    if read == 2:
        assert _state_reads(fixture) == 2
        assert _runs_reads(fixture) == 0, _calls(fixture)
    elif read == 3:
        assert _state_reads(fixture) == 10
        assert _sleeps(fixture) == ["2"] * 7, _sleeps(fixture)
    else:
        assert _state_reads(fixture) == 4
        assert _runs_reads(fixture) == 1


def test_m_a_file_list_that_adds_a_workflow_by_certification_refuses_set_moved(
    tmp_path: Path,
) -> None:
    # Reads 1 to 3 list only scripts files (CI alone); read 4, in the final
    # verdict call, adds a skills file, so merge-pr now requires Skills CI
    # too. CI's green run alone is not the set merge-pr requires, so nothing
    # is certified.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY)
    _state_steps(fixture, {}, {}, {}, {"files": REVIEW_ONLY + [SKILLS_FILE]})
    result = _invoke(
        fixture,
        [_run(2301, READY_HEAD)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    _not_certified_by(result, _set_moved(BOTH_SET, CI_ONLY_SET))
    assert _state_reads(fixture) == 4


def test_m_a_file_list_that_drops_a_workflow_by_certification_refuses_set_moved(
    tmp_path: Path,
) -> None:
    # Equality, not a subset: read 4 drops the skills file, so the set shrinks
    # to CI alone, and that refuses as a set that moved too.
    fixture = _fixture(tmp_path)
    _filtered(fixture, [SKILLS_FILE])
    _state_steps(fixture, {}, {}, {}, {"files": REVIEW_ONLY})
    result = _invoke(
        fixture,
        [_run(2311, READY_HEAD), _run(2312, READY_HEAD, workflow_id=40)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    _not_certified_by(result, _set_moved(CI_ONLY_SET, BOTH_SET))


def test_n_a_new_base_oid_that_selects_the_same_set_still_certifies(tmp_path: Path) -> None:
    # Reads 2 to 4 name new baseRefOids (and so new compare endpoints), and
    # read 3 on a new changedFiles count, with the same file list: the set is
    # the same, so roll-land certifies, with the clean MERGE-ASK line. Only
    # the pre-flip selection prints a skipped line; every later read is quiet.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY)
    _state_steps(fixture, {}, {"base_oid": "e" * 40}, {"base_oid": "f" * 40, "changed": "2"})
    result = _invoke(
        fixture,
        [_run(1601, READY_HEAD)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=1601 (CI)"
    ]
    assert result.stderr.count("roll-land: skipped:") == 1, result.stderr
    assert _skip_line("Skills CI", SKILLS_PATH) in result.stderr.splitlines()
    assert _state_reads(fixture) == 4
    calls = _calls(fixture)
    for oid in ("b" * 40, "e" * 40, "f" * 40):
        assert any(
            call.endswith(f"repos/owner/repo/compare/{oid}...{READY_HEAD}") for call in calls
        ), (oid, calls)


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        (
            {"compare_fail": True},
            f"pr_files_unresolved: compare_unreadable: gh api {COMPARE_ENDPOINT} failed",
        ),
        (
            {"files": [[f"scripts/f{number}.py", None] for number in range(300)]},
            "compare_files_capped: the comparison lists 300 files, its cap of 300",
        ),
    ],
    ids=["compare-unreadable", "compare-capped"],
)
def test_o_a_recompute_that_cannot_be_made_refuses_by_the_readers_name(
    tmp_path: Path, step: dict, reason: str
) -> None:
    # The final verdict call's recompute cannot be made: it refuses by the
    # reader's name and never falls back to the waited set.
    fixture = _fixture(tmp_path)
    _state_steps(fixture, {}, {}, {}, step)
    result = _invoke(fixture, [_run(2401, READY_HEAD)])

    assert result.returncode == 7, (result.returncode, result.stdout, result.stderr)
    lines = [line for line in result.stderr.splitlines() if line.startswith("roll-land: " + reason)]
    assert len(lines) == 1, result.stderr
    assert NOT_CERTIFIED in result.stderr
    assert "MERGE-ASK:" not in result.stdout
    assert _state_reads(fixture) == 4


def test_p_a_set_that_moves_during_the_wait_refuses_at_that_poll(tmp_path: Path) -> None:
    # The file list gains a skills file only once roll-land has read the runs
    # (in poll 1): the change lands during the wait, and poll 2's verdict
    # call recomputes the set and refuses it, with no MERGE-ASK, though CI's
    # run is green by then.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY)
    fixture.env["GH_STATE_AFTER_WAIT"] = json.dumps({"files": REVIEW_ONLY + [SKILLS_FILE]})
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps(
        [[_in_progress(2501, READY_HEAD)], [_run(2501, READY_HEAD)]]
    )
    result = _invoke(
        fixture, [], workflows=[CI_WORKFLOW, SKILLS_WORKFLOW], head_files=BOTH_FILES,
        ci_wait_min=10,
    )

    _not_certified_by(result, _set_moved(BOTH_SET, CI_ONLY_SET))
    assert _sleeps(fixture) == ["30"] + ["2"] * 7, _sleeps(fixture)
    assert _runs_reads(fixture) == 1


def test_q_a_set_that_moved_across_the_flip_refuses_before_any_wait(tmp_path: Path) -> None:
    # Read 1 selects CI alone; the read right after the flip's read-back
    # selects CI and Skills CI. Skills CI never gets a run here, so waiting
    # would only end at the bound: roll-land refuses at once, with no poll.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY)
    _state_steps(fixture, {}, {"files": REVIEW_ONLY + [SKILLS_FILE]})
    result = _invoke(
        fixture,
        [_run(2601, READY_HEAD)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    _not_certified_by(result, _set_moved(BOTH_SET, CI_ONLY_SET))
    assert fixture.ready.exists()
    assert _runs_reads(fixture) == 0, _calls(fixture)
    assert _sleeps(fixture) == []
    assert _state_reads(fixture) == 2
    assert result.stderr.count("roll-land: skipped:") == 1, result.stderr


def test_q_a_push_before_the_read_back_recompute_refuses_before_any_wait(
    tmp_path: Path,
) -> None:
    # The state read after the read-back names another head: the recompute
    # cannot be made for the flipped head, so it refuses by the reader's
    # name, with no poll.
    fixture = _fixture(tmp_path)
    _state_steps(fixture, {}, {"head": LATER_HEAD})
    result = _invoke(fixture, [_run(2701, READY_HEAD)])

    _not_certified_by(
        result,
        f"roll-land: roll_land_required_head_moved: the pull request's head is {LATER_HEAD}, "
        f"not the head {READY_HEAD} roll-land read before the flip",
    )
    assert _runs_reads(fixture) == 0, _calls(fixture)


@pytest.mark.parametrize(
    "argv",
    [
        ["--revalidate", "not json", "owner/repo", "42", READY_HEAD, "<worktree>"],
        ["--revalidate", '{"a": 1}', "owner/repo", "42", READY_HEAD, "<worktree>"],
        ["--revalidate", "[1]", "owner/repo", "42", READY_HEAD, "<worktree>"],
        ["--revalidate", "[]", "owner/repo", "42", READY_HEAD],
        ["--revalidate", "[]", "owner/repo", "x42", READY_HEAD, "<worktree>"],
    ],
    ids=["not-json", "object", "not-strings", "five", "pr"],
)
def test_required_set_helper_refuses_malformed_revalidate_arguments_by_name(
    tmp_path: Path, argv: list[str]
) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    argv = [str(worktree) if arg == "<worktree>" else arg for arg in argv]
    result = subprocess.run(
        [sys.executable, "-I", str(HELPER), *argv],
        text=True,
        capture_output=True,
        env={"PATH": "/nonexistent", "HOME": str(tmp_path)},
    )

    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert result.stdout == (
        "roll_land_required_usage: roll_land_required.py --revalidate <waited set JSON> "
        "<owner/repo> <pr number> <head sha> <worktree>\n"
    )


# --- One certifier path (design pass 3): merge-pr's direct-path verdict -------
#
# roll-land judges no run, job or READY time of its own. Each poll of the
# wait, and the final check after the final head read, calls
# roll_land_required.py --runs-verdict, which calls
# merge_pr_runs.bound_runs_verdict, the function merge-pr.sh's direct path
# (merge_pr_runs.py check) calls: green, not_yet or refused. These tests pin
# that single path: the run binding (event, head branch, head repository),
# not_yet against refused, the wait's bound, the identity query, merge-pr's
# job rule on the macOS jobs, and parity with merge_pr_runs.py on one table.

AFTER_READY_AT = "2026-10-10T14:00:02Z"
OTHER_BRANCH = {"head_branch": "other/branch"}
DIRECT = ROOT / "scripts" / "merge_pr_runs.py"


def _judge_refuses(reason: str) -> str:
    """roll-land's line when merge-pr's direct-path verdict refuses READY_HEAD with `reason`."""
    return "roll-land: " + reason


def _bound(
    run_id: int,
    *,
    workflow: dict = CI_WORKFLOW,
    status: str = "completed",
    conclusion: object = "success",
    created_at: str = AFTER_READY_AT,
    **fields: object,
) -> dict[str, object]:
    """A run on READY_HEAD of `workflow`, bound to this pull request unless `fields` say otherwise."""
    run = _run(run_id, READY_HEAD, workflow_id=workflow["id"], created_at=created_at)
    run.update(status=status, conclusion=conclusion, path=workflow["path"], name=workflow["name"])
    run.update(fields)
    return run


def _ask(run_id: int, name: str = "CI") -> str:
    return f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run={run_id} ({name})"


def _load(path: Path, name: str):
    """A module from `path`, loaded without bytecode."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def test_r_a_post_ready_push_run_alone_never_certifies(tmp_path: Path) -> None:
    # The head's only post-READY run is a green push run. merge-pr's direct
    # path drops it (event=push), so the verdict is not_yet until the bound,
    # then refuses naming the push run.
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [_bound(2801, event="push")])

    _not_certified_by(result, "roll-land: run 2801 (CI) event=push not pull_request")
    assert STILL_PENDING.format(head=READY_HEAD, minutes=1) in result.stderr
    assert _sleeps(fixture) == ["30", "30"], _sleeps(fixture)


@pytest.mark.parametrize("case", ["s1-failed", "s2-in-progress"])
def test_s_a_same_sha_run_of_another_branch_beside_a_bound_green_run_certifies(
    tmp_path: Path, case: str
) -> None:
    # A pull_request run on the same sha from another head branch is not
    # this pull request's: merge-pr's binding drops it, failed (s1) or still
    # running (s2), so the bound green run certifies at poll 1, with no wait.
    fixture = _fixture(tmp_path)
    if case == "s1-failed":
        other = _bound(2902, conclusion="failure", **OTHER_BRANCH)
    else:
        other = _bound(2902, status="in_progress", conclusion=None, **OTHER_BRANCH)
    result = _invoke(fixture, [_bound(2901), other])

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [_ask(2901)]
    assert _sleeps(fixture) == [], _sleeps(fixture)
    assert _runs_reads(fixture) == 2


def test_s3_only_another_branchs_green_run_never_certifies(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [_bound(2903, **OTHER_BRANCH)])

    _not_certified_by(
        result, "roll-land: run 2903 (CI) head other/branch@owner/repo is not this pull request's"
    )


def test_t_a_run_that_has_not_started_is_waited_for_until_it_is_green(tmp_path: Path) -> None:
    # Poll 1: no bound run (a green push run is there throughout, and never
    # counts as started); poll 2: the bound run is queued; poll 3: green.
    fixture = _fixture(tmp_path)
    push = _bound(3001, event="push")
    fixture.env["GH_RUNS_SEQUENCE"] = json.dumps([
        [push],
        [push, _bound(3002, status="queued", conclusion=None)],
        [push, _bound(3002)],
    ])
    result = _invoke(fixture, [], ci_wait_min=10)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [_ask(3002)]
    assert _sleeps(fixture) == ["30", "30"], _sleeps(fixture)
    # Three polls, then the final verdict call.
    assert _runs_reads(fixture) == 4


def test_u_a_bound_run_that_never_appears_refuses_at_the_bound(tmp_path: Path) -> None:
    # A 2-minute bound: four 30-second waits, five polls, then exit 7 with
    # the last verdict's reason through refusal_line, and no MERGE-ASK.
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [], ci_wait_min=2)

    _not_certified_by(result, "roll-land: " + _missing(READY_HEAD))
    assert STILL_PENDING.format(head=READY_HEAD, minutes=2) in result.stderr.splitlines()
    assert _sleeps(fixture) == ["30"] * 4, _sleeps(fixture)
    assert _runs_reads(fixture) == 5


def test_v_a_terminal_red_refuses_without_waiting_for_the_bound(tmp_path: Path) -> None:
    # Every required workflow has a completed bound run after READY, and one
    # failed: nothing can turn it green by waiting, so the verdict is refused
    # at poll 1 and takes only the refusal's 8 tries, 2 seconds apart, never
    # the poll interval.
    fixture = _fixture(tmp_path)
    _filtered(fixture, [SKILLS_FILE])
    result = _invoke(
        fixture,
        [_bound(3101), _bound(3102, workflow=SKILLS_WORKFLOW, conclusion="failure")],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
        ci_wait_min=10,
    )

    _not_certified_by(
        result, "roll-land: run 3102 (Skills CI) status=completed conclusion=failure"
    )
    assert _sleeps(fixture) == ["2"] * 7, _sleeps(fixture)
    assert _runs_reads(fixture) == 8


def test_aa_the_identity_query_is_the_readers_plus_the_head_pins(tmp_path: Path) -> None:
    # The direct path binds runs by headRefName and headRepository and checks
    # headRefOid, so roll-land must send the augmented identity query, never
    # review_receipts.py's bare one: the reader's fields, then those two.
    reader = _load(ROOT / "scripts" / "review_receipts.py", "review_receipts_under_test_aa")
    direct = _load(DIRECT, "merge_pr_runs_under_test_aa")
    assert reader.PR_IDENTITY_QUERY.endswith("}}}")
    assert direct.DIRECT_PATH_IDENTITY_QUERY == (
        reader.PR_IDENTITY_QUERY[:-3] + " headRepository{nameWithOwner} headRefOid}}}"
    )

    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [_run(3201, READY_HEAD)])
    assert result.returncode == 0, result.stdout + result.stderr
    sent = [
        call for call in _calls(fixture)
        if call.startswith("api graphql") and "changedFiles" not in call
    ]
    # The pin after the read-back, poll 1, then the final verdict call.
    assert len(sent) == 3, sent
    for call in sent:
        assert f"query={direct.DIRECT_PATH_IDENTITY_QUERY} -f owner=owner" in call, call


def _python_calls(source: str) -> set:
    """Every attribute or name called anywhere in `source`."""
    called = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                called.add(node.func.attr)
            elif isinstance(node.func, ast.Name):
                called.add(node.func.id)
    return called


def test_z_roll_land_judges_runs_only_through_merge_prs_direct_path() -> None:
    helper_source = HELPER.read_text(encoding="utf-8")
    for path in (SCRIPT, HELPER):
        text = path.read_text(encoding="utf-8")
        for token in ("post_ready_runs_green", "actions/runs", "RunFilter", "binding_problem"):
            assert token not in text, (path.name, token)
    for token in ("_json_pages", "_ready_time", "head_branch_problem"):
        assert token not in helper_source, token
    assert "bound_runs_verdict" in _python_calls(helper_source)
    tree = ast.parse(DIRECT.read_text(encoding="utf-8"))
    check = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "check"]
    assert len(check) == 1
    called = {
        node.func.id for node in ast.walk(check[0])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert {"bound_identity", "bound_runs_verdict"} <= called, called


def test_h_roll_land_has_no_run_judge_and_no_stderr_merge_on_the_verdict_capture() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    for token in ('get("status")', 'get("conclusion")', '"jobs"', "workflow_runs", "MACOS_JOB_NAMES"):
        assert token not in source, token
    captures = [
        line for line in source.splitlines() if "--runs-verdict" in line and "$(" in line
    ]
    assert len(captures) == 1, captures
    assert "2>" not in captures[0], captures[0]


@pytest.mark.parametrize(
    "argv",
    [
        ["--runs-verdict", "[]", "owner/repo", "42", READY_HEAD, "<worktree>"],
        ["--runs-verdict", "[]", "owner/repo", "42", READY_HEAD, "<worktree>", "--pinned"],
        ["--runs-verdict", "[]", "owner/repo", "42", READY_HEAD, "<worktree>", "--pin", "x"],
        ["--pin-identity", "owner/repo", "42"],
        ["--pin-identity", "owner/repo", "x42", "<worktree>"],
    ],
    ids=["verdict-six", "verdict-no-file", "verdict-flag", "pin-three", "pin-pr"],
)
def test_verdict_and_pin_helpers_refuse_malformed_arguments_by_name(
    tmp_path: Path, argv: list[str]
) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    argv = [str(worktree) if arg == "<worktree>" else arg for arg in argv]
    result = subprocess.run(
        [sys.executable, "-I", str(HELPER), *argv],
        text=True,
        capture_output=True,
        env={"PATH": "/nonexistent", "HOME": str(tmp_path)},
    )

    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    usage = (
        "roll_land_required.py --runs-verdict <waited set JSON> <owner/repo> <pr number> "
        "<head sha> <worktree> --pinned <identity file>"
        if argv[0] == "--runs-verdict"
        else "roll_land_required.py --pin-identity <owner/repo> <pr number> <identity file>"
    )
    assert result.stdout == f"roll_land_required_usage: {usage}\n"
    assert result.stderr == ""


def test_a_verdict_call_that_raises_is_refused_never_green(
    required_modules, monkeypatch, capsys
) -> None:
    # An exception inside --runs-verdict prints one rendered line and exits
    # 2 (refused), never 0 and never a traceback.
    helper, _reader = required_modules

    def failing():
        raise ValueError("x\x1b[2J y\r z " + FORGED_ASK)

    monkeypatch.setattr(helper, "load_direct_path", failing)
    status = helper.main(
        ["--runs-verdict", "[]", "owner/repo", "42", READY_HEAD, "/nonexistent", "--pinned", "f"]
    )
    assert status == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == (
        "roll_land_required_failed: ValueError: x\\x1b[2J y\\r z\\u2028" + FORGED_ASK + "\n"
    ), captured.out


def test_a_pin_that_cannot_be_read_refuses_before_any_wait(tmp_path: Path) -> None:
    # The identity read after the read-back fails: nothing can be bound, so
    # roll-land refuses at once, with no verdict poll.
    fixture = _fixture(tmp_path)
    fixture.env["GH_IDENTITY_FAIL_AT"] = "1"
    result = _invoke(fixture, [_run(3501, READY_HEAD)])

    _not_certified_by(
        result,
        "roll-land: roll_land_identity_unreadable: gh api graphql exited 1: gh: identity read failed",
    )
    assert _runs_reads(fixture) == 0
    assert _sleeps(fixture) == []


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        (
            [{}, {"branch": "renamed/head"}],
            "head branch moved: headRefName fixture/head -> renamed/head",
        ),
        (
            [{"repository": "fork/repo"}],
            "head repository fork/repo is not the base repository owner/repo",
        ),
    ],
    ids=["renamed-between-pin-and-poll", "fork-head"],
)
def test_an_identity_that_does_not_bind_refuses_in_merge_prs_words(
    tmp_path: Path, steps: list, reason: str
) -> None:
    fixture = _fixture(tmp_path)
    fixture.env["GH_IDENTITY_STEPS"] = json.dumps(steps)
    result = _invoke(fixture, [_run(3601, READY_HEAD)])

    _not_certified_by(result, "roll-land: " + reason)


# (y) Parity on one table. Each row is fed to merge_pr_runs.py's main
# (merge-pr.sh's direct path) and to roll_land_required.py --runs-verdict,
# with one stubbed gh and a git that fetches from a fixture repository, and
# both must accept or refuse it alike, refusing in the same words.
PARITY_READY = "2026-10-10T13:00:00Z"
PARITY_AFTER = "2026-10-10T14:00:01Z"
PARITY_GH = r"""#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
joined = " ".join(args)
spec = json.loads(open(os.environ["PARITY_SPEC"], encoding="utf-8").read())
if args[:2] == ["api", "graphql"] and "changedFiles" in joined:
    print(json.dumps(spec["state"]))
    raise SystemExit(0)
if args[:2] == ["api", "graphql"]:
    print(spec["again"])
    raise SystemExit(0)
if args[:2] == ["api", "--jq"] and "/compare/" in joined:
    for pair in spec["files"]:
        print(json.dumps(pair))
    raise SystemExit(0)
if args[:1] == ["api"] and "/timeline" in joined:
    print(json.dumps([spec["timeline"]]))
    raise SystemExit(0)
if args[:1] == ["api"] and "pulls?head=" in joined:
    print(json.dumps([spec["pulls"]]))
    raise SystemExit(0)
if args[:1] == ["api"] and "/jobs?" in joined:
    run_id = joined.split("/runs/", 1)[1].split("/", 1)[0]
    print(json.dumps([{"jobs": spec["jobs"].get(run_id, [{"name": "test", "conclusion": "success"}])}]))
    raise SystemExit(0)
if args[:1] == ["api"] and "runs?head_sha=" in joined:
    print(json.dumps(spec["pages"]))
    raise SystemExit(0)
print("parity gh: unexpected " + joined, file=sys.stderr)
raise SystemExit(97)
"""
PARITY_GIT = """#!{python}
import os, sys
real = {real!r}
args = [os.environ["PARITY_REPOSITORY"] if arg == "https://github.com/{slug}.git" else arg
        for arg in sys.argv[1:]]
os.execv(real, [real, *args])
"""


def _parity_repo(root: Path, files: dict) -> tuple[Path, str]:
    """A fixture repository holding `files` in one commit: (its path, the commit)."""
    root.mkdir(parents=True)
    git = [REAL_GIT, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "-C", str(root)]
    environ = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    subprocess.run([*git, "init", "--quiet"], check=True, env=environ)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    subprocess.run([*git, "add", "--all"], check=True, env=environ)
    subprocess.run([*git, "commit", "--quiet", "-m", "fixture"], check=True, env=environ)
    head = subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True, env=environ
    ).stdout.strip()
    return root, head


def _identity(head: str, branch: str = "fixture/head", repository: str = "owner/repo") -> str:
    return json.dumps({"data": {"repository": {"pullRequest": {
        "headRefName": branch, "labels": {"totalCount": 0, "nodes": []},
        "headRepository": {"nameWithOwner": repository}, "headRefOid": head,
    }}}})


def _prun(run_id: int, head: str, **fields: object) -> dict:
    run = {
        "id": run_id, "name": "CI", "path": CI_PATH, "event": "pull_request", "head_sha": head,
        "head_branch": "fixture/head", "head_repository": {"full_name": "owner/repo"},
        "repository": {"full_name": "owner/repo"}, "status": "completed",
        "conclusion": "success", "created_at": PARITY_AFTER, "updated_at": PARITY_AFTER,
        "run_attempt": 1,
    }
    run.update(fields)
    return run


# name: (repository kind, runs (or pages, when a dict), extra spec fields, accepted)
PARITY_ROWS = {
    "green": ("simple", lambda h: [_prun(1, h)], {}, True),
    "r-push-run-only": ("simple", lambda h: [_prun(1, h, event="push")], {}, False),
    "s1-failed-other-branch": (
        "simple", lambda h: [_prun(1, h), _prun(2, h, head_branch="other", conclusion="failure")],
        {}, True,
    ),
    "s2-running-other-branch": (
        "simple",
        lambda h: [_prun(1, h), _prun(2, h, head_branch="other", status="in_progress", conclusion=None)],
        {}, True,
    ),
    "s3-other-branch-only": ("simple", lambda h: [_prun(1, h, head_branch="other")], {}, False),
    "t-final-push-and-bound": ("simple", lambda h: [_prun(1, h, event="push"), _prun(2, h)], {}, True),
    "u-no-run": ("simple", lambda h: [], {}, False),
    "v-failed": ("simple", lambda h: [_prun(1, h, conclusion="failure")], {}, False),
    "in-progress": ("simple", lambda h: [_prun(1, h, status="in_progress", conclusion=None)], {}, False),
    # A green run created in the READY second, or before it, certifies (owner decision 2026-11-23).
    "created-at-ready": ("simple", lambda h: [_prun(1, h, created_at=PARITY_READY)], {}, True),
    "malformed-runs-page": ("simple", lambda h: {"pages": [{"workflow_runs": "x"}]}, {}, False),
    "second-open-pr": (
        "simple", lambda h: [_prun(1, h)],
        {"pulls_extra": [{"number": 43, "state": "open", "closed_at": None, "head": {"ref": "fixture/head"}}]},
        False,
    ),
    "fork-head": ("simple", lambda h: [_prun(1, h)], {"repository": "fork/repo"}, False),
    "identity-moved": ("simple", lambda h: [_prun(1, h)], {"again_branch": "renamed/head"}, False),
    "no-workflow-file": ("none", lambda h: [_prun(1, h)], {}, False),
    "stale-ready": (
        "simple", lambda h: [_prun(1, h, created_at="2026-10-10T13:05:00Z")],
        {"timeline": [
            {"event": "ready_for_review", "created_at": PARITY_READY},
            {"event": "convert_to_draft", "created_at": "2026-10-10T13:30:00Z"},
        ]},
        # No timeline is read: the stale ready event changes nothing.
        True,
    ),
}


@pytest.fixture(scope="module")
def parity_repos(tmp_path_factory) -> dict:
    root = tmp_path_factory.mktemp("parity-repos")
    return {
        "simple": _parity_repo(root / "simple", {CI_PATH: "name: CI\non:\n  pull_request:\n"}),
        "filtered": _parity_repo(root / "filtered", {
            CI_PATH: "name: CI\non:\n  pull_request:\n    paths: ['docs/**']\n",
        }),
        "none": _parity_repo(root / "none", {"README.md": "no workflow\n"}),
    }


def _parity_run(
    tmp_path: Path, repos: dict, reader, helper, name: str, scripts: Path,
    row: tuple | None = None, waited: list | None = None,
) -> tuple:
    """(merge-pr's (accepted, reason), roll-land's (accepted, reason, exit)) for one row.

    `row` replaces PARITY_ROWS[name], and `waited` the waited set roll-land
    is given, when a test sets them.
    """
    kind, runs_of, extra, _accepted = row if row is not None else PARITY_ROWS[name]
    repository, head = repos[kind]
    files = [["scripts/review", None]]
    runs = runs_of(head)
    pages = runs["pages"] if isinstance(runs, dict) else [{"workflow_runs": runs}]
    state = {"data": {"repository": {
        "defaultBranchRef": {"name": "main"},
        "pullRequest": {
            "headRefOid": head, "baseRefName": "main", "baseRefOid": "b" * 40, "state": "OPEN",
            "isDraft": False, "body": "", "changedFiles": len(files),
        },
    }}}
    slug = extra.get("slug", "owner/repo")
    number = extra.get("number", 42)
    branch = extra.get("branch", "fixture/head")
    head_repo = extra.get("repository", slug)
    pinned = _identity(head, branch, head_repo)
    again = _identity(head, extra.get("again_branch", branch), head_repo)
    spec = {
        "state": state, "again": again, "files": files,
        "timeline": extra.get("timeline", [{"event": "ready_for_review", "created_at": PARITY_READY}]),
        "pulls": [{"number": number, "state": "open", "closed_at": None, "head": {"ref": branch}}]
        + extra.get("pulls_extra", []),
        "jobs": extra.get("job_lists", {}), "pages": pages,
    }
    work = tmp_path / name
    work.mkdir()
    (work / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (work / "files.txt").write_text("".join(json.dumps(pair) + "\n" for pair in files), encoding="utf-8")
    (work / "pin.json").write_text(pinned, encoding="utf-8")
    bin_dir = work / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(PARITY_GH, encoding="utf-8")
    (bin_dir / "git").write_text(PARITY_GIT.format(python=sys.executable, real=REAL_GIT, slug=slug), encoding="utf-8")
    for tool in ("gh", "git"):
        (bin_dir / tool).chmod(0o755)
    lane = receipt_rig.mkdir_private(work / receipt_rig.LANE_TMP)
    env = {key: value for key, value in os.environ.items() if key not in receipt_rig.TEMP_VARIABLES}
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}", TMPDIR=str(lane), HOME=str(work / "home"),
        PARITY_SPEC=str(work / "spec.json"), PARITY_REPOSITORY=str(repository),
    )
    merge = subprocess.run(
        [sys.executable, "-I", str(scripts / "merge_pr_runs.py"), *slug.split("/"), str(number), head,
         "--files", str(work / "files.txt"), "--pinned", pinned, "--identity", again],
        input=json.dumps(state).encode("utf-8"), capture_output=True, env=env, timeout=120,
    )
    if waited is None:
        waited = [] if kind == "none" else [CI_PATH]
    waited = json.dumps(waited)
    roll = subprocess.run(
        [sys.executable, "-I", str(scripts / "roll_land_required.py"), "--runs-verdict", waited,
         slug, str(number), head, str(repository), "--pinned", str(work / "pin.json")],
        capture_output=True, env=env, timeout=120,
    )
    merge_out = merge.stdout.decode("utf-8").strip()
    merge_outcome = (merge.returncode == 0 and merge_out == "ok", merge_out)
    roll_outcome = (roll.returncode == 0, roll.stdout.decode("utf-8").strip(), roll.returncode)
    return merge_outcome, roll_outcome, merge.stderr.decode("utf-8") + roll.stderr.decode("utf-8")


@pytest.mark.parametrize("declared", [True, False])
def test_hoard_roll_and_cli(tmp_path, required_modules, declared):
    helper, reader = required_modules
    data = receipt_rig.hoard_pr()
    workflows = receipt_rig.hoard_workflows(data)
    repo = _parity_repo(tmp_path / "local", workflows)
    # Only the OID changes for the local Git tree. An undeclared job must
    # refuse immediately (2), not enter still_pending's wait path (75).
    extra = {
        "slug": "smithadifd/hoard", "branch": data["pr"]["headRefName"], "number": data["pr"]["number"],
        "job_lists": {key: page["jobs"] for key, page in data["jobs"].items()},
    }
    if not declared:
        extra["job_lists"]["50709558138"][1]["name"] = "Other deploy"
    row = ("docs", lambda head: [dict(run, head_sha=head) for run in data["workflow_runs"]], extra, declared)
    merge, roll, stderr = _parity_run(
        tmp_path, {"docs": repo}, reader, helper, "hoard", ROOT / "scripts", row=row, waited=sorted(workflows),
    )
    if declared:
        assert merge == (True, "ok"), (merge, stderr)
        assert roll == (True, "50709558132\tCI\n50709558138\tDocs\n50709558151\tPR Title", 0), (roll, stderr)
    else:
        reason = "run 50709558138 (Docs) job Other deploy conclusion=skipped"
        assert merge == (False, reason), (merge, stderr)
        assert roll == (False, reason, 2), (roll, stderr)


def _assert_row_judged_alike(
    tmp_path: Path, repos: dict, reader, helper, name: str, row: tuple
) -> None:
    (merge_accepted, merge_reason), (roll_accepted, roll_out, roll_rc), stderr = _parity_run(
        tmp_path, repos, reader, helper, name, ROOT / "scripts", row=row
    )
    accepted = row[3]
    assert merge_accepted == accepted, (name, merge_reason, stderr)
    assert roll_accepted == merge_accepted, (name, merge_reason, roll_out, roll_rc, stderr)
    if accepted:
        assert roll_rc == 0 and roll_out.split("\t", 1)[1:] == ["CI"], (roll_out, stderr)
    else:
        assert roll_rc in (2, 75), (roll_rc, roll_out, stderr)
        assert roll_out == helper.refusal_line(merge_reason), (merge_reason, roll_out, stderr)


@pytest.mark.parametrize("name", sorted(PARITY_ROWS))
def test_y_merge_prs_direct_path_and_roll_land_judge_each_row_alike(
    tmp_path: Path, parity_repos: dict, required_modules, name: str
) -> None:
    helper, reader = required_modules
    _assert_row_judged_alike(tmp_path, parity_repos, reader, helper, name, PARITY_ROWS[name])


@pytest.mark.parametrize(
    ("kind", "waited"),
    [("filtered", []), ("simple", []), ("filtered", [CI_PATH])],
    ids=["empty-selection-empty-waited", "selected-but-empty-waited", "empty-selection"],
)
def test_a_runs_verdict_with_no_required_workflow_refuses_by_name(
    tmp_path: Path, parity_repos: dict, required_modules, kind: str, waited: list
) -> None:
    # A bound green run after READY is served in every case. With no
    # required workflow (an empty waited set, or a selection that comes back
    # empty) there is no run to certify, so --runs-verdict refuses
    # roll_land_no_required_workflow, never exit 0 with no row.
    helper, reader = required_modules
    _repository, head = parity_repos[kind]
    row = (kind, lambda h: [_prun(1, h)], {}, False)
    _merge, (accepted, out, rc), stderr = _parity_run(
        tmp_path, parity_repos, reader, helper, "no-required-" + kind + str(len(waited)),
        ROOT / "scripts", row=row, waited=waited,
    )

    assert (accepted, rc) == (False, 2), (out, rc, stderr)
    if kind == "filtered":
        assert out == NO_REQUIRED.format(head=head), (out, stderr)
    else:
        assert out == (
            "roll_land_no_required_workflow: the set roll-land waited for is empty, so it "
            f"has no run to certify; merge-pr requires {json.dumps([CI_PATH])} for this pull "
            "request"
        ), (out, stderr)


PIN_GH = r"""#!/usr/bin/env python3
import json, sys
print(json.dumps({"data": {"repository": {"pullRequest": {
    "headRefName": "fixture/head", "labels": {"totalCount": 0, "nodes": []},
    "headRepository": {"nameWithOwner": "owner/repo"}, "headRefOid": "%s",
}}}}))
""" % READY_HEAD


def test_a_pin_file_that_exists_is_never_overwritten(tmp_path: Path) -> None:
    # --pin-identity creates its file exclusively: a file already at the
    # path (planted, or a stale pin) refuses by name and keeps its bytes.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(PIN_GH, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    pin = tmp_path / "identity.json"
    pin.write_text("planted\n", encoding="utf-8")
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    result = subprocess.run(
        [sys.executable, "-I", str(HELPER), "--pin-identity", "owner/repo", "42", str(pin)],
        text=True, capture_output=True, env=env,
    )

    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert result.stdout.startswith(f"roll_land_identity_pin_unwritable: {pin}: "), result.stdout
    assert pin.read_text(encoding="utf-8") == "planted\n"

    fresh = tmp_path / "fresh.json"
    made = subprocess.run(
        [sys.executable, "-I", str(HELPER), "--pin-identity", "owner/repo", "42", str(fresh)],
        text=True, capture_output=True, env=env,
    )
    assert made.returncode == 0, (made.stdout, made.stderr)
    assert made.stdout == ""
    assert json.loads(fresh.read_text(encoding="utf-8"))["data"]["repository"]["pullRequest"][
        "headRefOid"
    ] == READY_HEAD


@pytest.mark.parametrize(
    "runs",
    [[], [("p", 7, "CI"), ("p", 8, "CI")], [("p", 0, "CI")], [("p", True, "CI")]],
    ids=["none", "two", "zero", "bool"],
)
def test_a_green_verdict_without_one_run_per_required_workflow_refuses(
    required_modules, runs: list
) -> None:
    # The MERGE-ASK rows need exactly one run with a positive id for each
    # required workflow; a green verdict that names none, two, or a bad id
    # refuses by name, before any row prints.
    helper, _reader = required_modules

    class Green:
        state = "green"

    verdict = Green()
    verdict.runs = runs
    with pytest.raises(helper.Refused) as refused:
        helper.rows_of(None, verdict, {"p": "CI"}, READY_HEAD)
    assert refused.value.args[0].startswith("roll_land_verdict_runs_incomplete: "), refused.value
    verdict.runs = [("p", 7, "CI")]
    assert helper.rows_of(None, verdict, {"p": "CI"}, READY_HEAD) == [(7, "CI")]


# --- The READY gate's delta carry (REVIEW-GATE-DOCS-DELTA1, TOC1) ----------------
#
# A head that holds only Claude-family receipts fails `review_receipts.py
# ready`. roll-land then reads the pull request's state and file list as
# merge-pr.sh does and runs `review_receipts.py unrelated <head> ...
# --without-ci`; it flips only on a line that names the snapshot head as both
# its approved head and its head and ends ` carry_delta=docs|tests carried=<A>`.
# The reader's own proof of that line is test_merge_pr.py's; here the mirror's
# reader answers `unrelated` with a fixed line, and every other command runs
# as it is.

CARRIED = "e" * 40
CARRY_READY_LINE = (
    f"ok unrelated approved={READY_HEAD} head={READY_HEAD} conditions=a,b,c,d base=main "
    f"base_oid={'b' * 40} files_sha256={'d' * 64} carry_delta=docs carried={CARRIED}"
)
READER_MAIN = 'if __name__ == "__main__":\n    sys.exit(main(sys.argv[1:]))\n'


def _stub_unrelated(fixture: Fixture, tmp_path: Path, line: str, rc: int = 0) -> Path:
    """The mirror's reader answers `unrelated` with `line` and exit `rc`, recording each call."""
    reader = fixture.script.parent / "review_receipts.py"
    text = reader.read_text(encoding="utf-8")
    assert text.endswith(READER_MAIN)
    stub = tmp_path / "carry-stub"
    stub.mkdir()
    (stub / "line").write_text(line, encoding="utf-8")
    reader.write_text(
        text[: -len(READER_MAIN)]
        + 'if __name__ == "__main__":\n'
        + '    if sys.argv[1:2] == ["unrelated"]:\n'
        + f"        stub = {str(stub)!r}\n"
        + '        with open(os.path.join(stub, "calls"), "a", encoding="utf-8") as handle:\n'
        + '            handle.write(json.dumps({"argv": sys.argv[1:], "stdin": sys.stdin.read()}) + "\\n")\n'
        + f'        if {rc} == 0 and open(os.path.join(stub, "line")).read() == {CARRY_READY_LINE!r}:\n'
        + '            entries = _target_receipts(sys.argv[3], int(sys.argv[4]), "owner/repo")\n'
        + '            write_review_render(sys.argv[-1], [(e["family"], e["doc"]) for e in entries])\n'
        + '        print(open(os.path.join(stub, "line"), encoding="utf-8").read())\n'
        + f"        sys.exit({rc})\n"
        + "    sys.exit(main(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    return stub


def _stub_calls(stub: Path) -> list:
    calls = stub / "calls"
    if not calls.exists():
        return []
    return [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]


def test_d1_a_claude_only_head_the_reader_carries_is_gated_then_flipped(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 2)
    _sol_receipt(fixture.store, CARRIED, 1)
    stub = _stub_unrelated(fixture, tmp_path, CARRY_READY_LINE)
    _row_item(Path(fixture.env["LEDGER_DB"]), "decisions-propose", "READY",
              "--head", CARRIED, "--value",
              "none — no material decision this build (builder-attested, transcribed 2026-10-10)")
    result = _invoke(fixture, [_run(630, READY_HEAD)])
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=630 (CI)" in result.stdout
    assert f"roll-land: review gate: delta carry: {CARRY_READY_LINE}" in result.stderr.splitlines()
    block = _posted_review(fixture)
    assert "Round 2; lane claude-empirical; family claude" in block
    assert "Round 1; lane sol; family gpt" in block
    assert "head eeeeeeee" in block
    calls = _stub_calls(stub)
    assert len(calls) == 1, calls
    argv = calls[0]["argv"]
    files = argv[5]
    assert argv == [
        "unrelated", READY_HEAD, str(fixture.store), "42", "--files", files,
        "--owner", "owner", "--repo", "repo", "--without-ci", "--render", argv[-1],
    ], argv
    # The state is the live read made before the flip: the draft at the snapshot head.
    pull = json.loads(calls[0]["stdin"])["data"]["repository"]["pullRequest"]
    assert (pull["headRefOid"], pull["isDraft"]) == (READY_HEAD, True)
    # Its temp files are gone, and the flip came after the read.
    assert not Path(files).exists()
    gh_calls = _calls(fixture)
    state = next(index for index, call in enumerate(gh_calls) if call.startswith("api graphql"))
    ready = next(index for index, call in enumerate(gh_calls) if call.startswith("pr ready"))
    assert state < ready, gh_calls


@pytest.mark.parametrize(
    ("line", "rc"),
    [
        pytest.param(CARRY_READY_LINE.removesuffix(f" carry_delta=docs carried={CARRIED}"), 0, id="plain"),
        pytest.param(
            CARRY_READY_LINE.removesuffix(f" carry_delta=docs carried={CARRIED}") + " single_family_docs", 0,
            id="single-family-docs",
        ),
        pytest.param(CARRY_READY_LINE.replace(f"approved={READY_HEAD}", f"approved={LATER_HEAD}"), 0,
                     id="another-approved-head"),
        pytest.param(CARRY_READY_LINE.replace(f"head={READY_HEAD} ", f"head={LATER_HEAD} "), 0,
                     id="another-head"),
        pytest.param(CARRY_READY_LINE.replace("carry_delta=docs", "carry_delta=code"), 0, id="unknown-kind"),
        pytest.param(CARRY_READY_LINE + " extra", 0, id="trailing-token"),
        pytest.param(CARRY_READY_LINE.replace("conditions=a,b,c,d", "conditions=a,b,c,d,e"), 0,
                     id="with-ci-conditions"),
        pytest.param(CARRY_READY_LINE, 2, id="reader-exit-2"),
        pytest.param("unrelated_update_refused: a receipt_carry_forward_reviewed_file_touched: x", 2,
                     id="refused"),
    ],
)
def test_d2_any_other_unrelated_outcome_keeps_the_ready_refusal(tmp_path: Path, line: str, rc: int) -> None:
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 2)
    stub = _stub_unrelated(fixture, tmp_path, line, rc)
    result = _invoke(fixture, [_run(631, READY_HEAD)])
    _gate_refused(fixture, result, "receipt_one_family_only: have claude, need claude and gpt")
    assert len(_stub_calls(stub)) == 1


@pytest.mark.parametrize("lane", ["sol", "none"])
def test_d3_only_a_claude_only_head_is_read_again(tmp_path: Path, lane: str) -> None:
    """A head whose missing family is Claude's, or a store with no receipt on it, never asks."""
    fixture = _fixture(tmp_path, reviewed=())
    if lane == "sol":
        _sol_receipt(fixture.store, READY_HEAD, 2)
        reason = "receipt_one_family_only: have gpt, need claude and gpt"
    else:
        reason = "receipt_missing: "
    stub = _stub_unrelated(fixture, tmp_path, CARRY_READY_LINE)
    result = _invoke(fixture, [_run(632, READY_HEAD)])
    _gate_refused(fixture, result, reason)
    assert _stub_calls(stub) == []


def test_d4_the_carry_reads_are_merge_prs_queries_verbatim() -> None:
    spec = importlib.util.spec_from_file_location(
        "roll_land_reader_for_queries", receipt_rig.SOURCE / "review_receipts.py"
    )
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    text = SCRIPT.read_text(encoding="utf-8")
    assert f"PR_STATE_QUERY='{module.PR_STATE_QUERY}'" in text
    assert f"COMPARE_FILES_JQ='{module.COMPARE_FILES_JQ}'" in text


# --- The READY trigger: a required workflow must run on ready_for_review ---
#
# The READY flip fires only the ready_for_review type of pull_request. A
# required workflow whose on.pull_request.types lack it (GitHub's default
# opened, synchronize, reopened among them) starts no run at the flip, so
# roll-land would wait out its bound and refuse "CI still pending". The
# first call of roll_land_required.py refuses roll_land_ready_not_triggered
# instead, before anything is posted: rc 2, no body edit, no flip, no push,
# no wait.

DEFAULT_TYPES_NAMED = "opened,synchronize,reopened (default)"
SKILLS_UNTYPED = "name: Skills CI\non:\n  pull_request:\n    paths: ['skills/**', 'README.md']\n"


def _not_triggered(path: str, types: str) -> str:
    return (
        f"roll_land_ready_not_triggered: workflow {path} runs on pull_request types {types}, "
        "which lack ready_for_review, so the READY flip starts no run of it and roll-land "
        "would wait out its bound; add ready_for_review to its on.pull_request.types, then "
        "rerun roll-land"
    )


def _refused_not_triggered(
    fixture: Fixture, result: subprocess.CompletedProcess[str], path: str, types: str
) -> None:
    """Refused by name before anything is posted, flipped, pushed or waited for, in one helper call."""
    line = _refused_before_any_wait(fixture, result, "roll_land_ready_not_triggered")
    assert line == "refuse: " + _not_triggered(path, types) + NOTHING_POSTED, line
    assert not fixture.pushed.exists(), "the refusal pushed a commit"
    assert _runs_reads(fixture) == 0, _calls(fixture)
    # One roll_land_required.py call, the first: one PR state read.
    assert _state_reads(fixture) == 1, _calls(fixture)
    assert "roll-land: skipped:" not in result.stderr, result.stderr


@pytest.mark.parametrize(
    ("text", "types"),
    [
        ("name: CI\non:\n  pull_request:\n", DEFAULT_TYPES_NAMED),
        ("name: CI\non:\n  pull_request:\n    paths: ['scripts/**']\n", DEFAULT_TYPES_NAMED),
        ("name: CI\non: pull_request\n", DEFAULT_TYPES_NAMED),
        ("name: CI\non: [pull_request, push]\n", DEFAULT_TYPES_NAMED),
        ('name: CI\n"on":\n  pull_request:\n', DEFAULT_TYPES_NAMED),
        (
            "name: CI\non:\n  pull_request:\n    types: [opened, synchronize, reopened]\n",
            "opened,synchronize,reopened",
        ),
        ("name: CI\non:\n  pull_request:\n    types: [opened, labeled]\n", "opened,labeled"),
    ],
    ids=[
        "null-pull-request",
        "mapping-without-types",
        "string-on",
        "list-on",
        "quoted-on-key",
        "three-default-types-listed",
        "opened-and-labeled",
    ],
)
def test_rt_a_required_workflow_without_ready_for_review_refuses_before_any_post(
    tmp_path: Path, text: str, types: str
) -> None:
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: text})
    result = _invoke(fixture, [_bound(3301)])

    _refused_not_triggered(fixture, result, CI_PATH, types)


def test_rt_the_first_required_workflow_without_ready_for_review_is_named(tmp_path: Path) -> None:
    # A skills file changed, so CI and Skills CI are both required. CI lists
    # ready_for_review; Skills CI does not, so the refusal names Skills CI.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY + [SKILLS_FILE], {CI_PATH: CI_FILTERED, SKILLS_PATH: SKILLS_UNTYPED})
    result = _invoke(
        fixture,
        [_bound(3311), _bound(3312, workflow=SKILLS_WORKFLOW)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    _refused_not_triggered(fixture, result, SKILLS_PATH, DEFAULT_TYPES_NAMED)


def test_rt_required_workflows_are_checked_in_sorted_path_order(tmp_path: Path) -> None:
    # Both required workflows lack ready_for_review: the first in sorted path
    # order, ci.yml, is the one named.
    fixture = _fixture(tmp_path)
    ci_untyped = "name: CI\non:\n  pull_request:\n    types: [opened]\n"
    _filtered(fixture, REVIEW_ONLY + [SKILLS_FILE], {CI_PATH: ci_untyped, SKILLS_PATH: SKILLS_UNTYPED})
    result = _invoke(
        fixture,
        [_bound(3313), _bound(3314, workflow=SKILLS_WORKFLOW)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    _refused_not_triggered(fixture, result, CI_PATH, "opened")


def test_rt_a_skipped_workflow_without_ready_for_review_is_not_checked(tmp_path: Path) -> None:
    # Skills CI lacks ready_for_review, but its paths filter matches no file
    # of the pull request: roll-land does not wait for it, so it is not
    # checked, and roll-land certifies on CI's run as before.
    fixture = _fixture(tmp_path)
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: CI_FILTERED, SKILLS_PATH: SKILLS_UNTYPED})
    result = _invoke(
        fixture,
        [_bound(3321)],
        workflows=[CI_WORKFLOW, SKILLS_WORKFLOW],
        head_files=BOTH_FILES,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert _ask(3321) in result.stdout, result.stdout
    assert result.stdout.count("MERGE-ASK:") == 1, result.stdout
    assert _skip_line("Skills CI", SKILLS_PATH) in result.stderr.splitlines(), result.stderr
    assert "roll_land_ready_not_triggered" not in result.stdout + result.stderr


def test_rt_a_required_workflow_with_ready_for_review_flips_and_certifies(tmp_path: Path) -> None:
    # ready_for_review alone is enough: the flip starts the run, and roll-land
    # certifies on it with one helper call before the flip.
    fixture = _fixture(tmp_path)
    ready_only = "name: CI\non:\n  pull_request:\n    types: [ready_for_review]\n"
    _filtered(fixture, REVIEW_ONLY, {CI_PATH: ready_only})
    result = _invoke(fixture, [_bound(3331)])

    assert result.returncode == 0, result.stdout + result.stderr
    assert _ask(3331) in result.stdout, result.stdout
    assert fixture.ready.exists(), "the PR was never marked ready"


# ready_trigger_types, the grammar, on the documents themselves: each accepted
# form, and each near miss refused by the reader's name (never read as yes).

TRIGGER_PATH = ".github/workflows/ci.yml"


def _trigger_reader():
    helper = _load(HELPER, "roll_land_required_under_test_trigger")
    return helper, helper.load_reader()


@pytest.mark.parametrize(
    ("doc", "types", "default"),
    [
        ({True: "pull_request"}, ["opened", "synchronize", "reopened"], True),
        ({"on": ["pull_request", "push"]}, ["opened", "synchronize", "reopened"], True),
        ({True: {"pull_request": None}}, ["opened", "synchronize", "reopened"], True),
        ({True: {"pull_request": {"paths": ["a/**"]}}}, ["opened", "synchronize", "reopened"], True),
        ({True: {"pull_request": {"types": ["ready_for_review"]}}}, ["ready_for_review"], False),
        (
            {"on": {"pull_request": {"types": ["opened", "ready_for_review"]}}},
            ["opened", "ready_for_review"],
            False,
        ),
        ({True: {"pull_request": {"types": ["opened"]}}}, ["opened"], False),
    ],
    ids=[
        "string", "list", "null", "no-types", "ready-only", "quoted-key-with-ready", "opened-only",
    ],
)
def test_rt_ready_trigger_types_reads_each_accepted_form(doc, types, default) -> None:
    helper, reader = _trigger_reader()
    assert helper.ready_trigger_types(reader, TRIGGER_PATH, doc) == (types, default)


@pytest.mark.parametrize(
    ("doc", "why"),
    [
        (["on"], "the workflow is not a mapping"),
        ({"name": "CI"}, "the workflow has no single `on` key"),
        ({"on": "push", True: "pull_request"}, "the workflow has no single `on` key"),
        ({True: {"push": None}}, "`on` names no `pull_request` trigger"),
        ({True: 3}, "`on` names no `pull_request` trigger"),
        ({True: {"pull_request": ["opened"]}}, "`on.pull_request` is not a mapping"),
        ({True: {"pull_request": {"types": "ready_for_review"}}}, "`on.pull_request.types` is not"),
        ({True: {"pull_request": {"types": []}}}, "`on.pull_request.types` is not"),
        ({True: {"pull_request": {"types": None}}}, "`on.pull_request.types` is not"),
        ({True: {"pull_request": {"types": ["Ready_For_Review"]}}}, "`on.pull_request.types` is not"),
        ({True: {"pull_request": {"types": ["ready_for_review "]}}}, "`on.pull_request.types` is not"),
        ({True: {"pull_request": {"types": ["ready_for_review", 3]}}}, "`on.pull_request.types` is not"),
    ],
    ids=[
        "not-a-mapping", "no-on", "two-on-keys", "no-pull-request", "on-a-number",
        "pull-request-a-list", "types-a-string", "types-empty", "types-null", "types-other-case",
        "types-trailing-space", "types-a-number",
    ],
)
def test_rt_ready_trigger_types_refuses_every_other_shape_by_the_readers_name(doc, why) -> None:
    helper, reader = _trigger_reader()
    with pytest.raises(reader.Refusal) as refused:
        helper.ready_trigger_types(reader, TRIGGER_PATH, doc)
    assert str(refused.value).startswith(f"workflow_paths_unreadable: {TRIGGER_PATH} ({why}"), str(
        refused.value
    )


def test_rt_a_required_workflow_git_cannot_show_refuses_by_the_readers_name(monkeypatch) -> None:
    # A required workflow whose blob git cannot show as UTF-8 text refuses
    # workflow_paths_unreadable; it is never read as running on READY.
    helper, reader = _trigger_reader()
    monkeypatch.setattr(reader, "_blob_text", lambda git_dir, head, path: None)
    with pytest.raises(reader.Refusal) as refused:
        helper.refuse_not_ready_triggered(reader, "/nonexistent", READY_HEAD, [TRIGGER_PATH])
    assert str(refused.value) == (
        f"workflow_paths_unreadable: {TRIGGER_PATH} (git cannot show it as UTF-8 text)"
    ), str(refused.value)


# --- The row's shape facts come from its ledger item, never the body (CP1 § 3.5) ---
#
# roll-land reads `row-item.sh facts <id> --pr <this PR>` before any GitHub
# read and flips only when the item holds a valid builder fact, a decided:
# note or the decisions-none note, and a link naming this PR. Every
# refusal exits 2 with nothing read from GitHub, posted or flipped.

NO_OLD_LINES = "## Scope\nImprove metadata.\n\n## Evidence\nTests passed.\n"
FACTS_DRAFT = "nothing was posted and the PR is still a draft"


def _mirror_row_item(fixture: Fixture, body: str) -> None:
    """Replace the mirror's row-item.sh link with a bash script running `body`."""
    helper = fixture.script.parent / "row-item.sh"
    helper.unlink()
    helper.write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8")
    helper.chmod(0o755)


def _facts_ledger(fixture: Fixture, **facts: object) -> Path:
    """A fresh ledger for this run (_write_ledger's keywords); LEDGER_DB names it."""
    db = fixture.scratch.parent / "facts-ledger" / "ledger.db"
    _write_ledger(db, **facts)
    fixture.env["LEDGER_DB"] = str(db)
    return db


def _facts_refused(
    fixture: Fixture, result: subprocess.CompletedProcess[str], reason: str
) -> str:
    """Refused by `reason` before any GitHub read: the body is never read, and
    nothing is posted or flipped."""
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    lines = [line for line in result.stderr.splitlines() if line.startswith("refuse: ")]
    assert len(lines) == 1, result.stderr
    assert lines[0].startswith("refuse: " + reason), lines[0]
    assert FACTS_DRAFT in lines[0], lines[0]
    assert _calls(fixture) == [], _calls(fixture)
    assert not fixture.ready.exists(), "the PR was flipped ready"
    assert "MERGE-ASK:" not in result.stdout
    return lines[0]


def _certified_on_facts(fixture: Fixture, result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"MERGE-ASK: owner/repo #42 head={READY_HEAD} run=" in result.stdout
    # The READY path makes no body read of its own (the old `--jq .body`).
    assert not [call for call in _calls(fixture) if "--jq .body" in call], _calls(fixture)


def test_facts_a_builder_fact_and_a_decided_note_flip_a_body_with_none_of_the_old_lines(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _facts_ledger(fixture, decisions_none=False, decided=True)
    fixture.env["GH_BODY"] = NO_OLD_LINES
    _certified_on_facts(fixture, _invoke(fixture, [_run(631, READY_HEAD)]))


def test_facts_the_old_body_lines_with_no_builder_fact_refuse(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _facts_ledger(fixture, builder=False)
    assert "Harness: test" in fixture.env["GH_BODY"]
    assert "Built-By: test" in fixture.env["GH_BODY"]
    assert "## Decision records\nD1: " in fixture.env["GH_BODY"]
    _facts_refused(
        fixture, _invoke(fixture, [_run(632, READY_HEAD)]),
        "roll_land_item_facts_missing: builder: item READY has no builder fact",
    )


BUILDER_NEAR_MISSES = [
    pytest.param(BUILDER_KEY, BUILDER_TEXT.replace("built-by", "Built-by"), id="other-case"),
    pytest.param(BUILDER_KEY, BUILDER_TEXT.replace("harness=", "harness= "), id="extra-space"),
    pytest.param(BUILDER_KEY, "- " + BUILDER_TEXT, id="bullet"),
    pytest.param(BUILDER_KEY, "```\n" + BUILDER_TEXT + "\n```", id="fence"),
    pytest.param(BUILDER_KEY, BUILDER_TEXT + " ", id="trailing-space"),
    pytest.param(BUILDER_KEY, BUILDER_TEXT.replace(" round=1", ""), id="missing-round"),
    pytest.param(BUILDER_KEY, BUILDER_TEXT.replace(" requested=-", ""), id="missing-requested"),
    pytest.param(BUILDER_KEY, BUILDER_TEXT.replace("round=1", "round=2"), id="round-not-the-keys"),
    pytest.param(
        BUILDER_KEY, BUILDER_TEXT.replace("model=claude-opus-5-5", "model=claude-sonnet-5-5"),
        id="model-not-the-keys",
    ),
    pytest.param(BUILDER_KEY, BUILDER_TEXT.replace("source=seat", "source=hand"), id="source-outside-grammar"),
    pytest.param(BUILDER_KEY, BUILDER_TEXT.replace("harness=claude", "harness=-claude"), id="harness-not-a-label"),
    pytest.param("row-item:builder:READY:r01:claude-opus-5-5", BUILDER_TEXT, id="key-round-leading-zero"),
    pytest.param("row-item:builder:READY:1:claude-opus-5-5", BUILDER_TEXT, id="key-round-without-r"),
    pytest.param("row-item:builder:READY:r1:claude-opus-5-5:x", BUILDER_TEXT, id="key-extra-part"),
]


@pytest.mark.parametrize("note_key,text", BUILDER_NEAR_MISSES)
def test_facts_a_malformed_builder_note_alone_refuses_by_name(
    tmp_path: Path, note_key: str, text: str
) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _facts_ledger(fixture, builder=False, notes=(("READY", note_key, text),))
    _facts_refused(
        fixture, _invoke(fixture, [_run(633, READY_HEAD)]),
        "roll_land_item_facts_malformed: builder: item READY holds 1 malformed note(s) "
        "under a builder key and no valid builder fact",
    )


def test_facts_a_valid_builder_fact_beside_a_malformed_one_flips(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _facts_ledger(
        fixture, notes=(("READY", "row-item:builder:READY:r2:claude-opus-5-5", BUILDER_TEXT),)
    )
    _certified_on_facts(fixture, _invoke(fixture, [_run(634, READY_HEAD)]))


@pytest.mark.parametrize("case", ["wrong-key", "other-item"])
def test_facts_the_builder_text_under_another_key_or_item_is_no_builder_fact(
    tmp_path: Path, case: str
) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    if case == "wrong-key":
        _facts_ledger(
            fixture, builder=False, notes=(("READY", "row-item:note:READY:builder", BUILDER_TEXT),)
        )
    else:
        db = _facts_ledger(fixture, builder=False)
        _row_item(db, "ensure", "OTHER", "--title", "other", "--source", "row:OTHER")
        _row_item(
            db, "builder", "OTHER", "--round", "1", "--built-by", "claude-opus-5-5",
            "--harness-label", "claude",
        )
        _ledger_cli(db, "note", "--idempotency-key", BUILDER_KEY, "OTHER", BUILDER_TEXT)
    _facts_refused(
        fixture, _invoke(fixture, [_run(635, READY_HEAD)]),
        "roll_land_item_facts_missing: builder: item READY has no builder fact",
    )


def test_facts_no_decision_fact_refuses(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _facts_ledger(fixture, decisions_none=False)
    _facts_refused(
        fixture, _invoke(fixture, [_run(636, READY_HEAD)]),
        "roll_land_item_facts_missing: decisions: item READY has no decided: note and no "
        "decisions-none note",
    )


@pytest.mark.parametrize(
    "text", ["Decided: keep it", "decided : keep it", "- decided: keep it", "the decided: part"],
    ids=["other-case", "space-before-colon", "bullet", "not-at-the-start"],
)
def test_facts_a_note_that_does_not_start_decided_is_no_decision(tmp_path: Path, text: str) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _facts_ledger(fixture, decisions_none=False, notes=(("READY", "row-item:note:READY:d1", text),))
    _facts_refused(
        fixture, _invoke(fixture, [_run(637, READY_HEAD)]),
        "roll_land_item_facts_missing: decisions: ",
    )


def test_facts_a_decided_note_after_leading_whitespace_is_a_decision(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _facts_ledger(
        fixture, decisions_none=False,
        notes=(("READY", "row-item:note:READY:d1", "  decided: keep it"),),
    )
    _certified_on_facts(fixture, _invoke(fixture, [_run(638, READY_HEAD)]))


def test_facts_a_decided_note_and_decisions_none_together_flip(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _facts_ledger(fixture, decided=True)
    _certified_on_facts(fixture, _invoke(fixture, [_run(639, READY_HEAD)]))


def test_facts_an_item_with_no_pr_link_refuses(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _facts_ledger(fixture, pr_links=())
    reason = _facts_refused(
        fixture, _invoke(fixture, [_run(640, READY_HEAD)]),
        f"roll_land_item_pr_mismatch: item READY has no link matching {PR_URL}",
    )
    assert f"row-item.sh link-pr READY {PR_URL}" in reason


def test_facts_a_link_to_another_pr_refuses_until_link_pr_names_this_one(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    db = _facts_ledger(fixture, pr_links=("https://github.com/owner/repo/pull/41",))
    _facts_refused(
        fixture, _invoke(fixture, [_run(641, READY_HEAD)]),
        f"roll_land_item_pr_mismatch: item READY has no link matching {PR_URL}",
    )
    _row_item(db, "link-pr", "READY", PR_URL)
    _certified_on_facts(fixture, _invoke(fixture, [_run(641, READY_HEAD)]))


def test_facts_a_legacy_prefixed_item_is_the_rows_item(tmp_path: Path) -> None:
    """rm-READY holds the facts; a bare READY item beside it holds none. The row
    resolves to rm-READY (row_item.resolve), so the flip goes ahead."""
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    db = _facts_ledger(fixture, legacy=True)
    _ledger_cli(db, "new", "--type=ticket", "--id=READY", "--title=bare READY")
    _certified_on_facts(fixture, _invoke(fixture, [_run(642, READY_HEAD)]))


@pytest.mark.parametrize("value", [None, ""], ids=["absent", "empty"])
def test_facts_an_unset_ledger_refuses(tmp_path: Path, value: str | None) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    if value is None:
        fixture.env.pop("LEDGER_DB")
    else:
        fixture.env["LEDGER_DB"] = value
    _facts_refused(
        fixture, _invoke(fixture, [_run(643, READY_HEAD)]),
        "roll_land_ledger_unset: LEDGER_DB is not set",
    )


@pytest.mark.parametrize("case", ["no-item", "no-database"])
def test_facts_a_row_with_no_item_refuses(tmp_path: Path, case: str) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    if case == "no-item":
        _facts_ledger(fixture, item="OTHER")
    else:
        absent = tmp_path / "absent-ledger"
        absent.mkdir()
        fixture.env["LEDGER_DB"] = str(absent / "ledger.db")
    _facts_refused(
        fixture, _invoke(fixture, [_run(644, READY_HEAD)]),
        "roll_land_item_missing: no ledger item for row READY (row_item_not_found READY)",
    )
    if case == "no-database":
        assert not (tmp_path / "absent-ledger" / "ledger.db").exists()


def test_facts_an_unreadable_ledger_refuses(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    bad = tmp_path / "bad-ledger" / "ledger.db"
    bad.parent.mkdir()
    bad.write_bytes(b"this is not a database\n" * 256)
    fixture.env["LEDGER_DB"] = str(bad)
    _facts_refused(
        fixture, _invoke(fixture, [_run(645, READY_HEAD)]),
        "roll_land_item_facts_unreadable: row-item.sh facts exited 2: row_item_",
    )


FACTS_LINE = "facts item=READY builder=1 builder_malformed=0 decided=0 decisions_none=1 pr_links=0 pr_match=0"
FACTS_LINE_NEAR_MISSES = [
    pytest.param(FACTS_LINE.replace("pr_match=0", "pr_match=1"), id="match-without-a-link"),
    pytest.param(FACTS_LINE.replace("item=READY", "item=OTHER"), id="another-item"),
    pytest.param(FACTS_LINE.replace("item=READY", "item=rm-OTHER"), id="another-legacy-item"),
    pytest.param(FACTS_LINE.replace("builder=1", "builder=01"), id="leading-zero"),
    pytest.param(FACTS_LINE.replace("decisions_none=1", "decisions_none=2"), id="flag-not-0-or-1"),
    pytest.param(FACTS_LINE + " extra=1", id="extra-field"),
    pytest.param(FACTS_LINE.replace("facts ", "Facts "), id="other-case"),
    pytest.param(FACTS_LINE.replace(" decided=0", ""), id="missing-field"),
    pytest.param(FACTS_LINE.replace("builder=1 ", "builder=1  "), id="extra-space"),
    pytest.param("", id="empty"),
]


@pytest.mark.parametrize("line", FACTS_LINE_NEAR_MISSES)
def test_facts_a_line_outside_its_grammar_refuses(tmp_path: Path, line: str) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _mirror_row_item(fixture, f"printf '%s\\n' {shlex.quote(line)}\nexit 0")
    _facts_refused(
        fixture, _invoke(fixture, [_run(646, READY_HEAD)]),
        "roll_land_item_facts_unreadable: the facts line is outside its grammar: ",
    )


@pytest.mark.parametrize("item", ["READY", "rm-READY"])
def test_facts_the_read_takes_the_fixed_labels_and_a_line_in_grammar_flips(
    tmp_path: Path, item: str
) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    record = tmp_path / "facts-call"
    _mirror_row_item(
        fixture,
        f'printf "%s\\n" "$LEDGER_DB" "$@" > {shlex.quote(str(record))}\n'
        f"printf '%s\\n' {shlex.quote(FACTS_LINE.replace('item=READY', 'item=' + item).replace('pr_links=0 pr_match=0', 'pr_links=1 pr_match=1'))}",
    )
    _certified_on_facts(fixture, _invoke(fixture, [_run(647, READY_HEAD)]))
    assert record.read_text(encoding="utf-8").splitlines() == [
        fixture.env["LEDGER_DB"], "facts", "READY", "--pr", PR_URL,
        "--harness", "roll-land", "--agent", "roll-land:READY",
    ]


@pytest.mark.parametrize("rc", [1, 3, 4])
def test_facts_any_other_helper_failure_refuses_as_unreadable(tmp_path: Path, rc: int) -> None:
    fixture = _fixture(tmp_path, reviewed=(READY_HEAD,))
    _mirror_row_item(fixture, f"echo 'row_item_somewhere_else READY' >&2\nexit {rc}")
    _facts_refused(
        fixture, _invoke(fixture, [_run(648, READY_HEAD)]),
        f"roll_land_item_facts_unreadable: row-item.sh facts exited {rc}: row_item_somewhere_else READY",
    )


# Decisions preparation: real derive-only CLI and ledger verbs, isolated gh.
PREPARE = Path(os.environ.get("ROLL_PREPARE_SCRIPT", ROOT / "scripts/roll-prepare-decisions.py"))
DECISION_RECORD = "D1: keep a head-bound index because approval is head-bound — reversible"


def _prepare_context(tmp_path):
    db = tmp_path / "prepare-ledger" / "ledger.db"
    _row_item(db, "ensure", "PREPARE", "--title", "prepare", "--source", "row:PREPARE")
    path = tmp_path / "builder-return.md"
    path.write_text("## Decisions\n" + DECISION_RECORD + "\n", encoding="utf-8")
    bin_dir = tmp_path / "prepare-bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text('#!/bin/sh\nprintf \'{"headRefOid":"%s"}\\n\' "$PREPARE_LIVE_HEAD"\n')
    gh.chmod(0o755)
    env = _ledger_env(db)
    env.update(PATH=str(bin_dir) + os.pathsep + os.environ["PATH"], PREPARE_LIVE_HEAD=READY_HEAD)
    return db, path, env


def _prepare(path, env, head=READY_HEAD, *options, timeout=10):
    return subprocess.run(
        [sys.executable, str(PREPARE), "PREPARE", str(path), head,
         "--pr", "owner/repo#42", *options], env=env, capture_output=True, text=True, timeout=timeout)


def _proposal(db, head=READY_HEAD):
    return subprocess.run(
        ["bash", str(ROW_ITEM), "decisions-show", "PREPARE", "--head", head,
         "--harness", "test", "--agent", "fixture"],
        env=_ledger_env(db), capture_output=True, text=True, timeout=10)


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.parametrize("inline", [False, True])
def test_prepare_walk_derives_proposes_and_merge_guard_accepts(tmp_path, empty, inline):
    db, path, env = _prepare_context(tmp_path)
    if empty:
        path.write_text("## Decisions\nnone — no material decision this build\n")
    if inline:
        path.write_text("## Decisions: " + ("none — no material decision this build" if empty else DECISION_RECORD) + "\n")
    _row_item(db, "note", "PREPARE", "--key", "ruling", "decided: director ruling is not a build decision")
    result = _prepare(path, env)
    assert result.returncode == 0, result.stderr
    derived = subprocess.run(
        [sys.executable, str(ROOT / "skills/session-handoff/row_state_writeback.py"),
         "--derive-only", "--row", "PREPARE", "--pr", "owner/repo#42", "--decision-return", str(path)],
        env=env, capture_output=True, text=True)
    shown = _proposal(db)
    assert shown.stdout == "DECISIONS: " + derived.stdout, "proposal differs from confirm-merge parser"
    candidate = path.with_name(path.name + f".decisions-{READY_HEAD}.txt")
    assert candidate.read_bytes() == derived.stdout.encode(), "candidate bytes differ from derived value"
    assert f"sha256={hashlib.sha256(candidate.read_bytes()).hexdigest()}" in result.stdout, "candidate digest mismatch"
    sys.path.insert(0, str(ROOT / "scripts"))
    from merge_pr_decisions import check_decisions
    def runner(argv):
        return subprocess.run(argv, env=env, capture_output=True)
    checked = check_decisions(str(ROW_ITEM), ["PREPARE"], READY_HEAD, "", "test", runner)
    assert checked.status == "ok", "merge guard rejected automatically prepared proposal"
    assert _prepare(path, env, READY_HEAD, "--check").returncode == 0


@pytest.mark.parametrize("source", [
    "", "## Decisions\nD1: missing reversibility\n",
    "## Decisions\nD1: valid — reversible\nD2: malformed\n",
    "## Decisions\nnone — no material decision this build\nD1: malformed\n",
    "## Decisions\nnone — no material decision this build\nD1: valid — reversible\n",
    "## Decisions\nd1: valid — reversible\n",
    "## Decisions\nD1: valid — reversible\nD2:  missing separator\n",
    "## Decisions\n```\nD1: valid — reversible\n```\n",
    *[
        pytest.param(
            "## Decisions\n" + first + "\n" + malformed.format(n=n) + "\n",
            id=f"hidden-{shape}-{kind}",
        )
        for kind, first, n in [
            ("records", "D1: valid — reversible", 2),
            ("empty", "none — no material decision this build", 1),
        ]
        for shape, malformed in [
            ("inline-decisions", "Decisions: D{n} chose x"),
            ("heading-decisions", "## Decisions: D{n} chose x"),
            ("inline-records", "Decision records: D{n} chose x"),
            ("heading-records", "## dEcIsIoN rEcOrDs: D{n} chose x"),
            ("checked", "- [x] D{n}: malformed"),
            ("unchecked", "- [ ] D{n}: malformed"),
            ("bullet", "• D{n}: malformed"),
            ("dash", "– D{n}: malformed"),
            ("table", "| D{n} | malformed |"),
            ("backticks", "`D{n}`: malformed"),
            ("nbsp", "\u00a0D{n}: malformed"),
            ("html-summary", "<summary>D{n}: malformed</summary>"),
            ("later-table-column", "| Decision | D{n} | malformed |"),
            ("letter-paren", "a) D{n}: malformed"),
            ("upper-letter-period", "A. D{n}: malformed"),
            ("roman-period", "i. D{n}: malformed"),
            ("singular-decision", "Decision D{n}: malformed"),
            ("underscore-emphasis", "_D{n}_: malformed"),
        ]
    ],
    pytest.param(
        "## Decisions\n- D1: chose a · D2: also b — reversible by c\n- D2 chose x\n",
        id="embedded-record-id",
    ),
])
def test_prepare_malformed_return_is_owed_and_writes_nothing(tmp_path, source):
    db, path, env = _prepare_context(tmp_path)
    path.write_text(source)
    result = _prepare(path, env)
    assert result.returncode == 3, "malformed builder return was proposed"
    assert f"DECISIONS owed: PREPARE return={path}" in result.stderr
    assert _proposal(db).returncode == 1
    assert not list(tmp_path.glob("*.decisions-*.txt")), "malformed return emitted a candidate"


LINE_SEPARATORS = [
    pytest.param(separator, id=name)
    for name, separator in [
        ("line-separator", "\u2028"), ("paragraph-separator", "\u2029"),
        ("vertical-tab", "\x0b"), ("form-feed", "\x0c"), ("next-line", "\x85"),
        ("file-separator", "\x1c"), ("group-separator", "\x1d"),
        ("record-separator", "\x1e"), ("carriage-return", "\r"), ("crlf", "\r\n"),
    ]
]


@pytest.mark.parametrize("separator", LINE_SEPARATORS)
def test_prepare_splitlines_units_reject_unparsed_record(tmp_path, separator):
    db, path, env = _prepare_context(tmp_path)
    path.write_text("## Decisions\nD1: valid — reversible" + separator + "D2: malformed\n")
    result = _prepare(path, env)
    assert result.returncode == 3, "unparsed splitlines record was proposed"
    assert f"DECISIONS owed: PREPARE return={path}" in result.stderr
    assert _proposal(db).returncode == 1, "unparsed splitlines record wrote a proposal"
    assert not list(tmp_path.glob("*.decisions-*.txt")), "unparsed record emitted a candidate"


@pytest.mark.parametrize("separator", LINE_SEPARATORS)
def test_prepare_splitlines_units_agree_with_deriver(tmp_path, separator):
    db, path, env = _prepare_context(tmp_path)
    path.write_text("## Decisions\nD1: valid — reversible" + separator + "D2: valid — reversible\n")
    derived = subprocess.run(
        [sys.executable, str(ROOT / "skills/session-handoff/row_state_writeback.py"),
         "--derive-only", "--row", "PREPARE", "--pr", "owner/repo#42", "--decision-return", str(path)],
        env=env, capture_output=True, text=True, timeout=10)
    assert derived.returncode == 0 and " · D2: valid — reversible" in derived.stdout
    result = _prepare(path, env)
    assert result.returncode == 0, result.stderr
    assert _proposal(db).stdout == "DECISIONS: " + derived.stdout, "helper and deriver line units differ"


@pytest.mark.parametrize("line", [
    *[DECISION_RECORD + "\n" + malformed for malformed in [
        "<summary>D2: malformed</summary>", "| Decision | D2 | malformed |",
        "a) D2: malformed", "A. D2: malformed", "i. D2: malformed",
        "Decision D2: malformed", "_D2_: malformed",
    ]],
    *[pytest.param(DECISION_RECORD + separator.values[0] + "D2: malformed",
                   id=separator.id) for separator in LINE_SEPARATORS],
])
def test_prepare_check_refuses_unparsed_line_with_existing_proposal(tmp_path, line):
    db, path, env = _prepare_context(tmp_path)
    assert _prepare(path, env).returncode == 0
    before = _proposal(db).stdout
    candidates = {p: p.read_bytes() for p in tmp_path.glob("*.decisions-*.txt")}
    path.write_text("## Decisions\n" + line + "\n")
    result = _prepare(path, env, READY_HEAD, "--check")
    assert result.returncode == 3, "preflight accepted unparsed decision-bearing line"
    assert f"DECISIONS owed: PREPARE return={path}" in result.stderr
    assert _proposal(db).stdout == before, "read-only refusal changed the proposal"
    assert {p: p.read_bytes() for p in tmp_path.glob("*.decisions-*.txt")} == candidates


def test_prepare_prose_d_number_is_refused_fail_closed_tradeoff(tmp_path):
    """Accepted trade: a D-number prose reference can refuse an otherwise valid return."""
    db, path, env = _prepare_context(tmp_path)
    path.write_text("## Decisions\n" + DECISION_RECORD + "\nSee D2 in the earlier discussion.\n")
    result = _prepare(path, env)
    assert result.returncode == 3, "fail-closed coverage accepted an unparsed prose D-number"
    assert f"DECISIONS owed: PREPARE return={path}" in result.stderr
    assert _proposal(db).returncode == 1
    assert not list(tmp_path.glob("*.decisions-*.txt"))


LOWERCASE_LABELS = [
    pytest.param("d2: chose z — reversible", id="complete-lowercase-record"),
    pytest.param("d2: malformed", id="incomplete-lowercase-record"),
    pytest.param("d2 chose z", id="bare-lowercase-token"),
    pytest.param("- d2: chose z — reversible", id="bulleted-lowercase-record"),
]


@pytest.mark.parametrize("lowercase", LOWERCASE_LABELS)
def test_prepare_lowercase_decision_label_is_counted_and_refused(tmp_path, lowercase):
    """Guarded: D_TOKEN case-insensitivity. The deriver never derives a lowercase
    label, so only the inventory can notice it; without it D1 alone is proposed."""
    db, path, env = _prepare_context(tmp_path)
    path.write_text("## Decisions\n" + DECISION_RECORD + "\n" + lowercase + "\n")
    result = _prepare(path, env)
    assert result.returncode == 3, "a lowercase decision line was dropped and D1 alone proposed"
    assert f"DECISIONS owed: PREPARE return={path}" in result.stderr
    assert _proposal(db).returncode == 1, "lowercase label return wrote a proposal"
    assert not list(tmp_path.glob("*.decisions-*.txt")), "lowercase label return emitted a candidate"


@pytest.mark.parametrize("lowercase", LOWERCASE_LABELS)
def test_prepare_check_refuses_lowercase_label_with_existing_proposal(tmp_path, lowercase):
    db, path, env = _prepare_context(tmp_path)
    assert _prepare(path, env).returncode == 0
    before = _proposal(db).stdout
    path.write_text("## Decisions\n" + DECISION_RECORD + "\n" + lowercase + "\n")
    result = _prepare(path, env, READY_HEAD, "--check")
    assert result.returncode == 3, "preflight accepted a return with a dropped lowercase decision"
    assert f"DECISIONS owed: PREPARE return={path}" in result.stderr
    assert _proposal(db).stdout == before, "read-only refusal changed the proposal"


def test_prepare_uppercase_record_beside_nothing_lowercase_still_derives(tmp_path):
    """Control: the case-insensitive inventory does not refuse a clean uppercase return."""
    db, path, env = _prepare_context(tmp_path)
    path.write_text("## Decisions\n" + DECISION_RECORD + "\nD2: chose z — reversible\n")
    result = _prepare(path, env)
    assert result.returncode == 0, result.stderr
    assert "D2: chose z — reversible" in _proposal(db).stdout


def test_prepare_check_fifo_refuses_without_blocking(tmp_path):
    db, path, env = _prepare_context(tmp_path)
    fifo = tmp_path / "return.fifo"
    os.mkfifo(fifo)
    try:
        result = _prepare(fifo, env, READY_HEAD, "--check", timeout=2)
    except subprocess.TimeoutExpired:
        pytest.fail("FIFO blocked preflight before descriptor validation")
    assert result.returncode == 3, "preflight accepted a FIFO return"
    assert f"DECISIONS owed: PREPARE return={fifo}" in result.stderr
    assert _proposal(db).returncode == 1
    assert not list(tmp_path.glob("*.decisions-*.txt"))


def test_prepare_nonregular_descriptor_is_refused_before_read(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PREPARE.parent))
    helper = _load(PREPARE, "prepare_nonregular")
    fifo = tmp_path / "return.fifo"
    os.mkfifo(fifo)
    with pytest.raises(OSError, match="return is not a regular file"):
        with helper.open_return(fifo):
            pytest.fail("nonregular descriptor reached the read boundary")


def test_prepare_check_symlink_is_refused(tmp_path):
    db, path, env = _prepare_context(tmp_path)
    assert _prepare(path, env).returncode == 0
    before = _proposal(db).stdout
    link = tmp_path / "return-link.md"
    link.symlink_to(path)
    result = _prepare(link, env, READY_HEAD, "--check")
    assert result.returncode == 3, "preflight followed a symlink return"
    assert f"DECISIONS owed: PREPARE return={link}" in result.stderr
    assert _proposal(db).stdout == before
    assert not list(tmp_path.glob("return-link.md.decisions-*.txt"))


def test_prepare_absent_return_never_uses_decisions_none(tmp_path):
    db, path, env = _prepare_context(tmp_path)
    _row_item(db, "decisions-none", "PREPARE")
    missing = path.with_name("absent.md")
    result = _prepare(missing, env)
    assert result.returncode == 3, "absent return was proposed from ledger notes"
    assert str(missing) in result.stderr
    assert _proposal(db).returncode == 1


def test_prepare_exact_head_retry_conflict_and_fix_round(tmp_path):
    db, path, env = _prepare_context(tmp_path)
    result = _prepare(path, env)
    assert result.returncode == 0, result.stderr
    original = _proposal(db).stdout
    assert _prepare(path, env).returncode == 0, "identical retry refused"
    path.write_text("## Decisions\nD1: new choice — reversible\n")
    conflict = _prepare(path, env)
    assert conflict.returncode == 3, "conflicting proposal overwritten"
    assert "row_item_decisions_proposal_terminal" in conflict.stderr
    assert _proposal(db).stdout == original, "first proposal was lost"
    moved = _prepare(path, env, LATER_HEAD)
    assert moved.returncode == 3, "moved head received old proposal"
    assert "roll_prepare_decisions_head_mismatch" in moved.stderr
    assert _proposal(db, LATER_HEAD).returncode == 1, "old head substituted for live head"
    env["PREPARE_LIVE_HEAD"] = LATER_HEAD
    assert _prepare(path, env, LATER_HEAD).returncode == 0
    shown = _proposal(db, LATER_HEAD).stdout
    assert "new choice" in shown and "head-bound index" not in shown, "fix round accumulated prior Dn"


def test_prepare_next_day_retry_keeps_original_date(tmp_path):
    db, path, env = _prepare_context(tmp_path)
    path.write_text("## Decisions\nnone — no material decision this build\n")
    value = "none — no material decision this build (builder-attested, transcribed 2000-01-01)"
    _row_item(db, "decisions-propose", "PREPARE", "--head", READY_HEAD, "--value", value)
    assert _prepare(path, env).returncode == 0, "date-only retry refused"
    assert _prepare(path, env, READY_HEAD, "--check").returncode == 0, "date-only preflight drifted"
    assert _proposal(db).stdout == "DECISIONS: " + value + "\n", "retry changed original attestation date"


def test_prepare_reviewer_copy_cap_is_not_ledger_cap(tmp_path):
    db, path, env = _prepare_context(tmp_path)
    path.write_text("## Decisions\nD1: " + "é" * 4100 + " — reversible\n")
    result = _prepare(path, env)
    assert result.returncode == 3, "oversized reviewer copy silently truncated or accepted"
    assert "roll_prepare_decisions_review_copy_over_cap" in result.stderr
    assert _proposal(db).returncode == 1
    value = "D1: " + "é" * 4100 + " — reversible — owner/repo#42"
    _row_item(db, "decisions-propose", "PREPARE", "--head", READY_HEAD, "--value", value)
    assert _prepare(path, env, READY_HEAD, "--check").returncode == 0, "reviewer cap incorrectly applied to stored proposal"


@pytest.mark.parametrize("problem", ["missing", "drift", "malformed", "head-mismatch"])
def test_decisions_preflight_refuses_before_ready(tmp_path, problem):
    fixture = _fixture(tmp_path)
    if problem == "missing":
        db = tmp_path / "missing-proposal" / "ledger.db"
        _row_item(db, "ensure", "READY", "--title", "ready", "--source", "row:READY")
        _row_item(db, "builder", "READY", "--round", "1", "--built-by", "claude-opus-5-5", "--harness-label", "claude")
        _row_item(db, "decisions-none", "READY")
        _row_item(db, "link-pr", "READY", PR_URL)
        fixture.env["LEDGER_DB"] = str(db)
    elif problem == "head-mismatch":
        # Stale reviewed/local state is not proof of the live PR head.
        fixture.remote_head.write_text("d" * 40)
    else:
        (fixture.job / "decision-return.md").write_text(
            "## Decisions\nD1: changed — reversible\n" if problem == "drift" else "## Decisions\nD1: malformed\n")
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    assert result.returncode == (7 if problem == "head-mismatch" else 2), "unprepared decisions reached READY"
    if problem != "head-mismatch":
        assert "roll_land_decisions_unprepared" in result.stderr
    assert not fixture.ready.exists(), "unprepared decisions flipped READY"
    assert not any(call.startswith(("pr edit ", "pr ready ")) for call in _calls(fixture)), "unprepared decisions edited PR"
    assert "MERGE-ASK" not in result.stdout and "roll-land: next:" not in result.stderr


def test_prepare_carried_proposal_requires_identical_bytes(tmp_path):
    db, path, env = _prepare_context(tmp_path)
    assert _prepare(path, env).returncode == 0
    value = _proposal(db).stdout[11:].rstrip("\n")
    _row_item(db, "decisions-propose", "PREPARE", "--head", LATER_HEAD,
              "--value", value.replace("head-bound index", "different index"))
    result = _prepare(path, env, READY_HEAD, "--check", "--carried", LATER_HEAD)
    assert result.returncode == 3, "unequal carried-head proposal accepted"
    assert "roll_prepare_decisions_carry_mismatch" in result.stderr


@pytest.mark.parametrize("missing", [True, False])
def test_decisions_carry_preflight_refuses_before_ready(tmp_path, missing):
    fixture = _fixture(tmp_path, reviewed=())
    _claude_receipt(fixture.store, READY_HEAD, 2)
    _sol_receipt(fixture.store, CARRIED, 1)
    _stub_unrelated(fixture, tmp_path, CARRY_READY_LINE)
    if not missing:
        _row_item(Path(fixture.env["LEDGER_DB"]), "decisions-propose", "READY",
                  "--head", CARRIED, "--value", "D1: different choice — reversible — owner/repo#42")
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    assert result.returncode == 2, "carried proposal mismatch reached READY"
    assert "roll_land_decisions_unprepared" in result.stderr
    assert not fixture.ready.exists(), "carried proposal mismatch flipped READY"
    assert not any(call.startswith(("pr edit ", "pr ready ")) for call in _calls(fixture))
    assert "MERGE-ASK" not in result.stdout and "roll-land: next:" not in result.stderr


def test_prepare_concurrent_writers_and_interrupted_write_retry(tmp_path):
    db, path, env = _prepare_context(tmp_path)
    argv = [sys.executable, str(PREPARE), "PREPARE", str(path), READY_HEAD, "--pr", "owner/repo#42"]
    first = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    second = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    first_out, first_err = first.communicate(timeout=15)
    second_out, second_err = second.communicate(timeout=15)
    assert first.returncode == second.returncode == 0, "concurrent identical writers disagreed: " + first_err + second_err
    expected = _proposal(db).stdout
    assert first_out.splitlines()[0] == second_out.splitlines()[0], "concurrent candidate values differ"
    assert _prepare(path, env).returncode == 0, "retry after committed write refused"
    assert _proposal(db).stdout == expected, "retry changed committed proposal"


def test_prepare_live_head_moves_after_derivation_writes_neither_head(tmp_path):
    db, path, env = _prepare_context(tmp_path)
    # gh runs only after derive-only and candidate emission. A different live
    # head here models a push during derivation, not a stale tracking ref.
    env["PREPARE_LIVE_HEAD"] = LATER_HEAD
    result = _prepare(path, env)
    assert result.returncode == 3, "head changed during preparation but proposal was written"
    assert "roll_prepare_decisions_head_mismatch" in result.stderr
    assert _proposal(db, READY_HEAD).returncode == 1, "old head was written after live head moved"
    assert _proposal(db, LATER_HEAD).returncode == 1, "new head was substituted without review"
    env["PREPARE_LIVE_HEAD"] = READY_HEAD
    assert _prepare(path, env).returncode == 0, "retry after interrupted preparation refused"
    assert _proposal(db).returncode == 0, "retry lost proposal after candidate emission"


def test_prepare_return_changes_before_proposal_writes_nothing(tmp_path):
    db, path, env = _prepare_context(tmp_path)
    gh = Path(env["PATH"].split(os.pathsep)[0]) / "gh"
    gh.write_text(
        '#!/bin/sh\nprintf "## Decisions\\nD1: changed — reversible\\n" > "$PREPARE_RETURN"\n'
        'printf \'{"headRefOid":"%s"}\\n\' "$PREPARE_LIVE_HEAD"\n')
    env["PREPARE_RETURN"] = str(path)
    result = _prepare(path, env)
    assert result.returncode == 3, "changed return was approved by stale derivation"
    assert "return changed before proposal" in result.stderr
    assert _proposal(db).returncode == 1, "changed return wrote stale proposal"


@pytest.mark.parametrize("empty", [False, True])
def test_decisions_walk_prepares_then_reaches_merge_step_without_merge(tmp_path, empty):
    fixture = _fixture(tmp_path)
    db = tmp_path / "walk-ledger" / "ledger.db"
    _row_item(db, "ensure", "READY", "--title", "ready", "--source", "row:READY")
    _row_item(db, "builder", "READY", "--round", "1", "--built-by", "claude-opus-5-5", "--harness-label", "claude")
    _row_item(db, "decisions-none", "READY")
    _row_item(db, "link-pr", "READY", PR_URL)
    fixture.env["LEDGER_DB"] = str(db)
    path = fixture.job / "decision-return.md"
    path.write_text("## Decisions\n" + ("none — no material decision this build" if empty else DECISION_RECORD) + "\n")
    candidate = path.with_name(path.name + f".decisions-{READY_HEAD}.txt")
    first = subprocess.run(
        [sys.executable, str(PREPARE), "READY", str(path), READY_HEAD, "--pr", "owner/repo#42", "--candidate-only"],
        env=fixture.env, capture_output=True, text=True, timeout=10)
    assert first.returncode == 0, first.stderr
    reviewer_copy = candidate.read_bytes()
    absent = subprocess.run(
        ["bash", str(ROW_ITEM), "decisions-show", "READY", "--head", READY_HEAD,
         "--harness", "test", "--agent", "fixture"],
        env=fixture.env, capture_output=True, text=True, timeout=10)
    assert absent.returncode == 1, "candidate-only wrote a proposal before reviewer dispatch"
    prepared = subprocess.run(
        [sys.executable, str(PREPARE), "READY", str(path), READY_HEAD, "--pr", "owner/repo#42"],
        env=fixture.env, capture_output=True, text=True, timeout=10)
    assert prepared.returncode == 0, prepared.stderr
    assert candidate.read_bytes() == reviewer_copy, "proposal preparation changed the candidate supplied to reviewers"
    result = _invoke(fixture, [_run(301, READY_HEAD)])
    assert result.returncode == 0, result.stderr
    assert "MERGE-ASK:" in result.stdout and "roll-land: next:" in result.stderr, "prepared walk did not reach merge step"
    assert not any(call.startswith("pr merge ") for call in _calls(fixture)), "walk invoked a merge"
    sys.path.insert(0, str(ROOT / "scripts"))
    from merge_pr_decisions import check_decisions
    checked = check_decisions(str(ROW_ITEM), ["READY"], READY_HEAD, "", "test",
                              lambda argv: subprocess.run(argv, env=fixture.env, capture_output=True))
    assert checked.status == "ok", "walk reached merge without an acceptable proposal"


@pytest.mark.parametrize("problem", ["missing", "drift", "malformed-proposal"])
def test_prepare_read_only_preflight_refuses_missing_drift_and_malformed(tmp_path, problem):
    db, path, env = _prepare_context(tmp_path)
    if problem == "drift":
        assert _prepare(path, env).returncode == 0
        path.write_text("## Decisions\nD1: new choice — reversible\n")
    elif problem == "malformed-proposal":
        _ledger_cli(db, "note", "--idempotency-key",
                    "row-item:decisions-proposed:PREPARE:" + READY_HEAD, "PREPARE", "DECISIONS: garbled")
    result = _prepare(path, env, READY_HEAD, "--check")
    assert result.returncode == 3, "read-only preflight accepted missing, drifted or malformed proposal"
    assert ("roll_prepare_decisions_proposal_unreadable" if problem == "malformed-proposal"
            else "roll_prepare_decisions_proposal_drift") in result.stderr, "proposal refused without its named reason"


def test_decisions_dry_run_plans_read_only_preflight_before_ready(tmp_path):
    fixture = _fixture(tmp_path)
    result = _invoke(fixture, [], extra_args=["--dry-run"])
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    index = next((i for i, line in enumerate(lines) if "roll-prepare-decisions.py" in line), None)
    assert index is not None, "dry run omitted decisions preflight"
    assert "--check" in lines[index], "dry run proposed instead of checking decisions"
    ready = next(i for i, line in enumerate(lines) if "gh pr ready " in line)
    assert index < ready, "dry run checked decisions after READY"
    assert _calls(fixture) == [], "dry run read or modified the PR"
