"""Behavioral contract for `scripts/train-pr.sh form`, `land`, `close` and `abort`.

Every test runs a scratch copy of the scripts (receipt_rig.make, plus the two
train files) against a real local git: a bare `origin.git` the proof clone
fetches from and pushes to, through a `git` on PATH that maps the repository's
GitHub URL to that bare repository, and a stubbed `gh` that serves each pull
request's state and file list, GitHub's comparison, the workflow runs in
`runs.json` and GitHub's update-branch merge, and records every call. The
receipts are written as the review runner writes them, at the guard tier,
naming each pull request's file digest. A landed member is simulated as
GitHub's squash: a commit with the member's predicted tree on main's tip,
recorded in the manifest as merge-pr.sh records it. `ready` runs a copy of
roll-land.sh; the stub serves the pull request view, `gh pr ready` (which
adds a ready_for_review event to the timeline it serves) and each run's jobs,
and `gh pr list` from `pr-list.json`. A flag file makes `gh pr create` fail,
print two URLs, SIGKILL the formation or replace the lock with a copy (a new
inode), makes the train push replace the lock, makes a state read run
another session's `abort` of the open id, makes `gh pr ready`
leave the draft or move the head, or makes the run list move the head (to a
commit with the same tree). `update-noop` makes update-branch exit 0 with no
update, as GitHub's stale read right after the call serves the old head,
`update-fail` makes it exit 1 (`HTTP 502 transient`) with no update, and
`update-snapshot` copies the manifest as it reads when update-branch runs.
`push-abort-first` runs another session's `abort` of the open id inside the
train push; `external-abort` simulates a noncooperating replacement after
that refusal to exercise defensive cleanup. `delete-races` makes a branch delete lose a race: another
call deletes the ref first and this delete exits 1. `delete-fail` makes a
branch delete exit 1 (`remote: Permission ... denied`) and leaves the ref on
origin; `delete-arms-ls-remote-fail` then makes every later `ls-remote`
fail, so the re-read after a refused delete fails. `delete-abort-first`
runs another session's whole `abort` of the open id (with the reason the
file names) inside a branch delete, before the delete reaches origin;
`delete-abort-after` runs it once this delete has
landed. Each runs once.
The settle time of a recorded update request is tested at fixed times: a
harness imports the scratch copy's train_pr and replaces its `_clock`.
Each fixture stages the pinned gate, with a private ledger and plugin.
The test StoreCheck refuses the same private lane temp as the writer.
Main carries five workflow files, so every train has expected workflows.
TRAIN_PR_SCRIPTS_UNDER_TEST
points the copy at another source (a mutated copy); the production files are
never changed.
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import select
import sqlite3
import shlex
import shutil
import stat
import subprocess
import sys

import pytest

import receipt_rig
import test_review_records as records


ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(os.environ.get("TRAIN_PR_SCRIPTS_UNDER_TEST", ROOT / "scripts"))
SLUG = "example/repo"
REPOSITORY = "https://github.com/example/repo.git"
TRAIN_NUMBER = 90
TRAIN_URL = f"https://github.com/{SLUG}/pull/{TRAIN_NUMBER}"
CLAUDE = "claude-opus-5-6"
SONNET = "claude-sonnet-5-6"
# The sol lane's served model and the pin the runner records as its
# requested_model (review_receipts.MODELS["sol"]).
SOL = "gpt-6.1-sol"
SOL_PIN = "openai-codex/gpt-6.1-sol"
TWENTY = "".join(f"line{number:02d}\n" for number in range(1, 21))
# The workflows on main: CI and Skills CI filter on paths, three run on every
# pull request.
TYPES = "    types: [opened, synchronize, reopened, ready_for_review]\n"
JOBS = "jobs: {a: {runs-on: x, steps: [{run: 'true'}]}}\n"
CI_PATH = ".github/workflows/ci.yml"
WORKFLOWS = {
    CI_PATH: ("name: CI\non:\n  pull_request:\n" + TYPES + "    branches: [main]\n"
              "    paths: ['launchd-kit/**', 'scripts/**']\n" + JOBS),
    ".github/workflows/skills-ci.yml": (
        "name: Skills CI\non:\n  pull_request:\n" + TYPES + "    paths: ['skills/**']\n" + JOBS),
    ".github/workflows/commit-identity.yml": "name: Commit identity\non:\n  pull_request:\n" + TYPES + JOBS,
    ".github/workflows/ledger-leak.yml": (
        "name: Ledger leak\non:\n  push:\n    branches: [main]\n  pull_request:\n" + TYPES + JOBS),
    ".github/workflows/workflow-triggers.yml": "name: Workflow triggers\non:\n  pull_request:\n" + TYPES + JOBS,
}
UNFILTERED = {
    ".github/workflows/commit-identity.yml": "Commit identity",
    ".github/workflows/ledger-leak.yml": "Ledger leak",
    ".github/workflows/workflow-triggers.yml": "Workflow triggers",
}
READY_AT = "2026-11-02T12:00:00Z"
AFTER_READY = "2026-11-02T12:00:05Z"


def url(number: int, slug: str = SLUG) -> str:
    return f"https://github.com/{slug}/pull/{number}"


def digest(paths) -> str:
    """The changed-files digest, computed here independently of the reader."""
    return hashlib.sha256(b"".join(p.encode("utf-8") + b"\0" for p in sorted(set(paths)))).hexdigest()


GH_STUB = r"""
import json, os, re, sys
from pathlib import Path

root = Path(os.environ["TRAIN_TEST_DIR"])
real = os.environ["MERGE_TEST_REAL_GIT"]
origin = str(root.parent / "origin.git")
args = sys.argv[1:]
with (root / "gh.log").open("a") as handle:
    handle.write(json.dumps(args) + "\n")


def flag(name):
    return (root / name).exists()


def flag_names(name, number):
    # A flag file that names pull request numbers applies to those only.
    return flag(name) and str(number) in (root / name).read_text().split()


def replace_lock():
    # Another call replaced the lock: the same bytes, a new inode.
    lock = root.parent / "scratch" / "trains" / "open.json"
    spare = lock.with_name("open.json.new")
    spare.write_bytes(lock.read_bytes())
    os.replace(spare, lock)


def move_train_head(name):
    # A push lands on the train branch: the served head becomes the commit
    # the flag file names (the test made it, with the same tree).
    path = root / ("state-%s.json" % os.environ["TRAIN_TEST_NUMBER"])
    doc = json.loads(path.read_text())
    doc["data"]["repository"]["pullRequest"]["headRefOid"] = (root / name).read_text().split()[0]
    path.write_text(json.dumps(doc))


def origin_git(*more, env=None):
    import subprocess
    environ = dict(os.environ if env is None else env, GIT_AUTHOR_NAME="GitHub",
                   GIT_AUTHOR_EMAIL="noreply@github.com", GIT_COMMITTER_NAME="GitHub",
                   GIT_COMMITTER_EMAIL="noreply@github.com")
    return subprocess.run([real, "--git-dir", origin, *more], capture_output=True, text=True,
                          check=True, env=environ).stdout.strip()


def runs():
    path = root / "runs.json"
    return json.loads(path.read_text()) if path.exists() else []


def save_runs(items):
    (root / "runs.json").write_text(json.dumps(items))


if args[:2] == ["api", "graphql"]:
    number = next(arg.split("=", 1)[1] for arg in args if arg.startswith("number="))
    if flag_names("abort-during-read", number):
        import subprocess
        # A second session tries to release the marker before the pending write.
        scratch = root.parent / "scratch"
        train_id = json.loads((scratch / "trains" / "open.json").read_text())["id"]
        done = subprocess.run(
            ["bash", str(root.parent / "toolkit-copy/scripts/train-pr.sh"), "abort", "--receipts",
             str(scratch / "receipts"), "--scratch", str(scratch), train_id, "--reason", "formation_interrupted"],
            capture_output=True, text=True)
        (root / "abort-during-read.out").write_text("%d\n%s%s" % (done.returncode, done.stdout, done.stderr))
    state = root / ("state-%s.json" % number)
    if not state.exists():
        print("gh: Could not resolve to a PullRequest", file=sys.stderr)
        raise SystemExit(1)
    sys.stdout.buffer.write(state.read_bytes())
    raise SystemExit(0)
if args[:1] == ["api"] and re.fullmatch(r"repos/example/repo/git/ref/heads/[^ ]+", args[-1]):
    if flag("main-fail"):
        print("gh: HTTP 502", file=sys.stderr)
        raise SystemExit(1)
    branch = args[-1].split("/heads/", 1)[1]
    sha = origin_git("rev-parse", "refs/heads/" + branch)
    print(json.dumps({"ref": "refs/heads/" + branch, "object": {"sha": sha, "type": "commit"}}))
    raise SystemExit(0)
if args[:2] == ["api", "--jq"]:
    match = re.fullmatch(r"repos/example/repo/compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})", args[-1])
    for state in sorted(root.glob("state-*.json")):
        pull = json.loads(state.read_text())["data"]["repository"]["pullRequest"]
        if match and match.groups() == (pull["baseRefOid"], pull["headRefOid"]):
            number = state.stem.split("-", 1)[1]
            for pair in json.loads((root / ("files-%s.json" % number)).read_text()):
                print(json.dumps(pair))
            raise SystemExit(0)
    print("gh: Not Found (HTTP 404)", file=sys.stderr)
    raise SystemExit(1)
if len(args) == 2 and args[0] == "api":
    # GitHub's comparison of two commits: how far each is from the other.
    match = re.fullmatch(r"repos/example/repo/compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})", args[1])
    if match:
        base, head = match.groups()
        behind = int(origin_git("rev-list", "--count", "%s..%s" % (head, base)))
        ahead = int(origin_git("rev-list", "--count", "%s..%s" % (base, head)))
        print(json.dumps({"status": "diverged" if behind and ahead else ("behind" if behind else "ahead"),
                          "ahead_by": ahead, "behind_by": behind, "files": []}))
        raise SystemExit(0)
if args[:3] == ["api", "--paginate", "--slurp"]:
    endpoint = args[3]
    match = re.fullmatch(r"repos/example/repo/actions/runs/([0-9]+)/jobs\?per_page=100", endpoint)
    if match:
        run = next(item for item in runs() if item["id"] == int(match.group(1)))
        jobs = run.get("jobs", [])
        print(json.dumps([{"total_count": len(jobs), "jobs": jobs}]))
        raise SystemExit(0)
    match = re.fullmatch(r"repos/example/repo/issues/([0-9]+)/timeline\?per_page=100", endpoint)
    if match:
        timeline = root / ("timeline-%s.json" % match.group(1))
        print(json.dumps([json.loads(timeline.read_text()) if timeline.exists() else []]))
        raise SystemExit(0)
    match = re.fullmatch(r"repos/example/repo/pulls\?(.*)", endpoint)
    if match:
        # The head-branch list: every served pull request whose head branch the
        # query names, then pulls-extra.json's on that branch.
        from urllib.parse import parse_qs
        head = parse_qs(match.group(1)).get("head", [""])[0]
        listed = []
        for state in sorted(root.glob("state-*.json")):
            pull = json.loads(state.read_text())["data"]["repository"]["pullRequest"]
            if "example:%s" % pull.get("headRefName") == head:
                listed.append({"number": int(state.stem.split("-", 1)[1]), "state": pull["state"].lower(),
                               "closed_at": None, "head": {"ref": pull["headRefName"]}})
        extra = root / "pulls-extra.json"
        for pull in json.loads(extra.read_text()) if extra.exists() else []:
            if "example:" + pull["head"]["ref"] == head:
                listed.append(pull)
        print(json.dumps([listed]))
        raise SystemExit(0)
    match = re.fullmatch(r"repos/example/repo/actions/runs\?(.*)", endpoint)
    if match:
        if flag("runs-move-head"):
            # The head moves while the runs are read: during certification.
            move_train_head("runs-move-head")
        query = dict(part.split("=", 1) for part in match.group(1).split("&"))
        listed = [{key: value for key, value in item.items() if key != "jobs"} for item in runs()
                  if "head_sha" not in query or item["head_sha"] == query["head_sha"]]
        print(json.dumps([{"total_count": len(listed), "workflow_runs": listed}]))
        raise SystemExit(0)
if args[:2] == ["pr", "view"]:
    pull = json.loads((root / ("state-%s.json" % args[2])).read_text())["data"]["repository"]["pullRequest"]
    print(json.dumps(pull))
    raise SystemExit(0)
if args[:2] == ["pr", "ready"]:
    if flag("ready-stays-draft"):
        # gh exits 0 and the pull request still reads draft.
        raise SystemExit(0)
    # The flip: no longer a draft, and a ready_for_review event at READY_AT.
    path = root / ("state-%s.json" % args[2])
    doc = json.loads(path.read_text())
    doc["data"]["repository"]["pullRequest"]["isDraft"] = False
    path.write_text(json.dumps(doc))
    if flag("ready-moves-head"):
        # A push lands across the flip.
        move_train_head("ready-moves-head")
    timeline = root / ("timeline-%s.json" % args[2])
    events = json.loads(timeline.read_text()) if timeline.exists() else []
    events.append({"event": "ready_for_review", "created_at": os.environ["TRAIN_TEST_READY_AT"]})
    timeline.write_text(json.dumps(events))
    raise SystemExit(0)
if args[:2] == ["pr", "update-branch"]:
    number = args[2]
    if flag("update-snapshot"):
        # The manifest as it reads when GitHub receives the call.
        [manifest] = sorted((root.parent / "scratch" / "trains").glob("*/train.json"))
        (root / "update-snapshot.json").write_bytes(manifest.read_bytes())
    if flag("update-fail"):
        # A transient failure: the call may or may not have reached GitHub.
        sys.stderr.write("HTTP 502 transient\n")
        raise SystemExit(1)
    if flag("update-noop"):
        raise SystemExit(0)
    path = root / ("state-%s.json" % number)
    doc = json.loads(path.read_text())
    pull = doc["data"]["repository"]["pullRequest"]
    head = pull["headRefOid"]
    tip = origin_git("rev-parse", "refs/heads/main")
    tree = origin_git("merge-tree", "--write-tree", head, tip).split()[0]
    if flag_names("update-tree-wrong", number):
        import subprocess, tempfile
        # GitHub's merge with a path no member changed.
        with tempfile.TemporaryDirectory() as scratch:
            env = dict(os.environ, GIT_INDEX_FILE=os.path.join(scratch, "index"))
            origin_git("read-tree", tree, env=env)
            blob = subprocess.run([real, "--git-dir", origin, "hash-object", "-w", "--stdin"], input="github\n",
                                  capture_output=True, text=True, check=True).stdout.strip()
            origin_git("update-index", "--add", "--cacheinfo", "100644,%s,zz-github.txt" % blob, env=env)
            tree = origin_git("write-tree", env=env)
    parents = [tip, head] if flag_names("update-shape-swap", number) else [head, tip]
    merged = origin_git("commit-tree", tree, "-p", parents[0], "-p", parents[1],
                        "-m", "Merge branch 'main' into pr-%s" % number)
    if flag("update-oid"):
        merged = (root / "update-oid").read_text()
    origin_git("update-ref", "refs/heads/pr-%s" % number, merged)
    pull["headRefOid"] = merged
    # GitHub reads the pull request's base again on the push: the tip it merged.
    pull["baseRefOid"] = tip
    path.write_text(json.dumps(doc))
    if flag("update-runs"):
        # The update's push starts runs on the new head: two unfinished, one done.
        items = runs()
        items += [
            {"id": 900, "name": "CI", "head_sha": merged, "status": "in_progress", "conclusion": None},
            {"id": 901, "name": "Skills CI", "head_sha": merged, "status": "queued", "conclusion": None},
            {"id": 902, "name": "Workflow triggers", "head_sha": merged, "status": "completed",
             "conclusion": "success"},
        ]
        save_runs(items)
    raise SystemExit(0)
if args[:2] == ["run", "cancel"]:
    items = runs()
    for item in items:
        if item["id"] == int(args[2]):
            item["status"], item["conclusion"] = "completed", "cancelled"
    save_runs(items)
    raise SystemExit(0)
if args[:2] == ["pr", "list"]:
    path = root / "pr-list.json"
    print(path.read_text() if path.exists() else "[]")
    raise SystemExit(0)
if args[:2] == ["pr", "create"]:
    if flag("pr-create-fail"):
        print("could not add label: 'train' not found", file=sys.stderr)
        raise SystemExit(1)
    if flag("pr-create-kill"):
        # The formation dies between the push and the pull request.
        os.kill(os.getppid(), 9)
        raise SystemExit(0)
    if flag("pr-create-two-urls"):
        # gh made a pull request and printed no single URL.
        print("https://github.com/example/repo/pull/90")
        print("https://github.com/example/repo/pull/91")
        raise SystemExit(0)
    if flag("pr-create-replace-lock"):
        # gh makes the pull request; meanwhile another call replaced the lock.
        replace_lock()
    print("https://github.com/example/repo/pull/%d" % int(os.environ["TRAIN_TEST_NUMBER"]))
    raise SystemExit(0)
if args[:2] == ["pr", "close"]:
    match = re.fullmatch(r"https://github\.com/example/repo/pull/([0-9]+)", args[2])
    path = root / ("state-%s.json" % match.group(1)) if match else None
    if path is not None and path.exists():
        doc = json.loads(path.read_text())
        doc["data"]["repository"]["pullRequest"]["state"] = "CLOSED"
        path.write_text(json.dumps(doc))
    raise SystemExit(0)
raise SystemExit(97)
"""

# Keep local reads (including the gate loader's Git checks) out of Python.
# URL translation and every command with fault injection still go to the stub.
GIT_DISPATCH = """#!/bin/sh
for arg do
    case "$arg" in
        https://github.com/example/repo.git|push|ls-remote|version|merge-tree)
            exec "$TRAIN_TEST_DIR/../bin/git-stub" "$@" ;;
    esac
done
exec "$MERGE_TEST_REAL_GIT" "$@"
"""

GIT_STUB = r"""
import json, os, subprocess, sys, tempfile
from pathlib import Path

root = Path(os.environ["TRAIN_TEST_DIR"])
real = os.environ["MERGE_TEST_REAL_GIT"]
origin = str(root.parent / "origin.git")
args = [origin if arg == "https://github.com/example/repo.git" else arg for arg in sys.argv[1:]]
if "push" in args:
    with (root / "git-push.log").open("a") as handle:
        handle.write(json.dumps(args) + "\n")
    if (root / "push-abort-first").exists() and "--delete" not in args:
        # A cooperating abort must refuse even before the push lands.
        scratch = root.parent / "scratch"
        train_id = json.loads((scratch / "trains" / "open.json").read_text())["id"]
        done = subprocess.run(
            ["bash", str(root.parent / "toolkit-copy/scripts/train-pr.sh"), "abort", "--receipts",
             str(scratch / "receipts"), "--scratch", str(scratch), train_id, "--reason", "formation_interrupted"],
            capture_output=True, text=True)
        (root / "push-abort-first.out").write_text("%d\n%s%s" % (done.returncode, done.stdout, done.stderr))
        if (root / "external-abort").exists():
            # A noncooperating process supplied an aborted record and removed
            # the marker. Exercise post-push branch ownership independently.
            path = scratch / "trains" / train_id / "train.json"
            doc = json.loads(path.read_text())
            doc.update(state="aborted", aborted_at=doc["pending_at"], abort_reason="formation_interrupted")
            renames = root / "push-abort-renames"
            if renames.exists():
                doc["branch"] = renames.read_text().split()[0]
            spare = path.with_name(".train.json.stub")
            spare.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
            spare.chmod(0o600)
            os.replace(spare, path)
            (scratch / "trains" / "open.json").unlink()
            (scratch / "trains.log").write_text(
                f"train-pr: train #0 {train_id} aborted reason=formation_interrupted landed=0/2\n")
        if (root / "push-abort-arms-ls-remote-fail").exists():
            (root / "ls-remote-fail").write_text("1")
    for name in ("delete-abort-first", "delete-abort-after"):
        armed = root / name
        if armed.exists() and "--delete" in args:
            # Another session's abort of the open id, once: before this delete
            # reaches origin (first) or after it landed (after).
            reason = armed.read_text().split()[0]
            armed.unlink()
            landed = subprocess.run([real, *args]) if name == "delete-abort-after" else None
            scratch = root.parent / "scratch"
            train_id = json.loads((scratch / "trains" / "open.json").read_text())["id"]
            done = subprocess.run(
                ["bash", str(root.parent / "toolkit-copy/scripts/train-pr.sh"), "abort", "--receipts",
                 str(scratch / "receipts"), "--scratch", str(scratch), train_id, "--reason", reason],
                capture_output=True, text=True)
            (root / (name + ".out")).write_text("%d\n%s%s" % (done.returncode, done.stdout, done.stderr))
            if landed is not None:
                raise SystemExit(landed.returncode)
            break
    if (root / "delete-arms-ls-remote-fail").exists() and "--delete" in args:
        # Every ls-remote after this delete fails: the re-read of a refused delete.
        (root / "ls-remote-fail").write_text("1")
    if (root / "delete-fail").exists() and "--delete" in args:
        # The delete is refused; the ref stays on origin.
        print("remote: Permission to example/repo.git denied to deploy key", file=sys.stderr)
        raise SystemExit(1)
    if (root / "delete-races").exists() and "--delete" in args:
        # Another call deletes the ref first; this delete then fails.
        subprocess.run([real, "--git-dir", origin, "update-ref", "-d", args[-1]], check=True)
        print("error: unable to delete '%s': remote ref does not exist" % args[-1], file=sys.stderr)
        raise SystemExit(1)
    if (root / "push-fail").exists() and "--delete" not in args:
        print("remote: Permission to example/repo.git denied", file=sys.stderr)
        raise SystemExit(1)
    if (root / "push-replace-lock").exists() and "--delete" not in args:
        # The push lands; meanwhile another call replaced the lock (a new inode).
        pushed = subprocess.run([real, *args])
        lock = root.parent / "scratch" / "trains" / "open.json"
        spare = lock.with_name("open.json.new")
        spare.write_bytes(lock.read_bytes())
        os.replace(spare, lock)
        raise SystemExit(pushed.returncode)
if "ls-remote" in args and (root / "ls-remote-fail").exists():
    print("fatal: unable to access 'https://github.com/example/repo.git/': Could not resolve host",
          file=sys.stderr)
    raise SystemExit(128)
if "version" in args and (root / "git-version-old").exists():
    print("git version 2.37.1")
    raise SystemExit(0)
if "merge-tree" in args and "--write-tree" in args:
    if (root / "merge-tree-unsupported").exists():
        print("error: unknown option `write-tree'", file=sys.stderr)
        print("usage: git merge-tree <base-tree> <branch1> <branch2>", file=sys.stderr)
        raise SystemExit(129)
    git_dir = args[args.index("--git-dir") + 1]
    ours, theirs = args[-2], args[-1]
    for mode in ("extra", "whitespace"):
        target = root / ("merge-tree-" + mode)
        if target.exists() and target.read_text().split()[0] == theirs:
            def git(*more, env=None, data=None):
                return subprocess.run([real, "--git-dir", git_dir, *more], capture_output=True,
                                      text=True, check=True, env=env, input=data).stdout.strip()
            with tempfile.TemporaryDirectory() as scratch:
                env = dict(os.environ, GIT_INDEX_FILE=os.path.join(scratch, "index"))
                if mode == "extra":
                    # The previous candidate plus a path no member changed:
                    # one path, as the member's one path, but not its path.
                    git("read-tree", ours, env=env)
                    blob = git("hash-object", "-w", "--stdin", data="extra\n")
                    git("update-index", "--add", "--cacheinfo", "100644,%s,zz-extra.txt" % blob, env=env)
                else:
                    # The real merge, with the member's file changed by whitespace only.
                    merged = subprocess.run([real, *args], capture_output=True, text=True).stdout.split()[0]
                    path = target.read_text().split()[1]
                    git("read-tree", merged, env=env)
                    text = git("show", "%s:%s" % (merged, path)) + "  \n"
                    blob = git("hash-object", "-w", "--stdin", data=text)
                    git("update-index", "--cacheinfo", "100644,%s,%s" % (blob, path), env=env)
                print(git("write-tree", env=env))
            raise SystemExit(0)
os.execv(real, [real, *args])
"""


def run_git(repo: Path, *args: str) -> str:
    environ = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(
        [*receipt_rig.GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True, env=environ,
    ).stdout.strip()


def default_items(*pairs):
    return [arg for target, _ in pairs for arg in ("--member-items", f"{target}=pr-{target.rsplit('/', 1)[1]}")]


def ledger_fixture(root):
    links = [(f"pr-{number}", url(number)) for number in (11, 12, 13)]
    return records.Fixture(root, items=[item for item, _ in links] + ["A", "B", "ZZITEM9", "LS4b", "A:x-z.w"],
                           links=links)


# One isolated interpreter per rig, not per receipt. A reply follows each
# real write so a test can snapshot the database or replace a document
# immediately. No ledger connection or admission is shared between calls.
WRITER = r"""
import json, os, sys
scripts, database, roots = sys.argv[1:]
sys.path.insert(0, scripts)
import review_records
rg = review_records.review_gate()
check = rg.store.StoreCheck(roots, rg.store.DATA_DIR / rg.store.SANDBOX_ROOTS_FILE,
                            environ=os.environ, gettempdir=lambda: os.environ["TMPDIR"])
for line in sys.stdin:
    path, sha = json.loads(line)
    result = review_records.write(database, path, sha, store_check=check, plugin_check=check)
    print(json.dumps(list(result)), flush=True)
"""


class Rig:
    def __init__(self, tmp: Path):
        self.tmp = Path(os.path.realpath(tmp))
        self.scripts = receipt_rig.make(self.tmp, SOURCE, records=True)
        self.ledger = ledger_fixture(self.tmp / "authority")
        self.db = self.ledger.db
        self.writer = None
        self.priors = {}
        for name in ("train-pr.sh", "train_pr.py", "roll-land.sh", "merge_pr_context.py", "merge_pr_unrelated.py"):
            shutil.copy2(SOURCE / name, self.scripts / name)
        receipt_rig.env(self.tmp)
        self.instrument(f"""
import tempfile
RG.store.StoreCheck.shipped = classmethod(lambda cls: cls(
    {str(self.ledger.temp_roots)!r}, RG.store.DATA_DIR / RG.store.SANDBOX_ROOTS_FILE,
    environ=os.environ, gettempdir=tempfile.gettempdir))
""")
        self.scratch = self.tmp / "scratch"
        self.scratch.mkdir(mode=0o755)
        self.store = self.scratch / "receipts"
        self.store.mkdir(mode=0o755)
        (self.store / "review-run.index").write_text("")
        self.dir = self.tmp / "gh"
        self.dir.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        python = f"#!{sys.executable} -IS\n"
        for name, text in (("gh", python + GH_STUB), ("git", GIT_DISPATCH), ("git-stub", python + GIT_STUB)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(self.origin)], check=True)
        self.repo = self.tmp / "checkout"
        self.repo.mkdir()
        run_git(self.repo, "init", "-q", "-b", "main")
        run_git(self.repo, "remote", "add", "origin", str(self.origin))
        self.commit_main({"README.md": "readme\n", "base.txt": "base\n", "docs/two.md": TWENTY,
                          "src/p.txt": TWENTY, "x": "x\n", **WORKFLOWS}, "base")

    # The repository.

    def instrument(self, code):
        with (self.scripts / "merge_pr_context.py").open("a") as stream:
            stream.write("\n" + code + "\n")

    def write_files(self, files: dict, deletes=(), renames=()) -> None:
        for old, new in renames:
            (self.repo / new).parent.mkdir(parents=True, exist_ok=True)
            run_git(self.repo, "mv", old, new)
        for path in deletes:
            run_git(self.repo, "rm", "-q", path)
        for path, text in files.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text)
        run_git(self.repo, "add", "-A")

    def commit_main(self, files: dict, message: str = "advance main") -> str:
        if message != "base":
            run_git(self.repo, "checkout", "-q", "main")
        self.write_files(files)
        run_git(self.repo, "commit", "-q", "-m", message)
        run_git(self.repo, "push", "-q", "origin", "main")
        return self.main()

    def main(self) -> str:
        return run_git(self.repo, "rev-parse", "main")

    def branch(self, number: int, files: dict, *, start: str = "main", deletes=(), renames=(),
               message: str = "change") -> str:
        run_git(self.repo, "checkout", "-q", "-B", f"pr-{number}", start)
        self.write_files(files, deletes, renames)
        run_git(self.repo, "commit", "-q", "-m", message)
        run_git(self.repo, "push", "-q", "-f", "origin", f"pr-{number}")
        return run_git(self.repo, "rev-parse", "HEAD")

    def merge_main_into(self, number: int) -> str:
        """The update-branch merge: the member's head, then main's tip."""
        run_git(self.repo, "checkout", "-q", f"pr-{number}")
        run_git(self.repo, "merge", "-q", "--no-edit", "main")
        run_git(self.repo, "push", "-q", "origin", f"pr-{number}")
        return run_git(self.repo, "rev-parse", "HEAD")

    def pairs(self, start: str, head: str) -> list:
        """GitHub's comparison file list: [filename, previous_filename], renames detected."""
        raw = run_git(self.repo, "diff", "--name-status", "-M", start, head)
        pairs = []
        for line in raw.splitlines():
            fields = line.split("\t")
            if fields[0].startswith("R"):
                pairs.append([fields[2], fields[1]])
            else:
                pairs.append([fields[1], None])
        return pairs

    def origin_git(self, *args: str) -> str:
        """A git command in the bare origin, GitHub's side of the fixture."""
        environ = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        return subprocess.run([*receipt_rig.GIT, "--git-dir", str(self.origin), *args], check=True,
                              capture_output=True, text=True, env=environ).stdout.strip()

    def origin_main(self) -> str:
        return self.origin_git("rev-parse", "refs/heads/main")

    # GitHub.

    def publish(self, number: int, head: str, *, base_oid: str | None = None, state: str = "OPEN",
                draft: bool = False, base: str = "main", served_head: str | None = None) -> list:
        base_oid = base_oid or self.main()
        start = run_git(self.repo, "merge-base", base_oid, head)
        pairs = self.pairs(start, head)
        (self.dir / f"files-{number}.json").write_text(json.dumps(pairs))
        (self.dir / f"state-{number}.json").write_text(json.dumps({"data": {"repository": {
            "nameWithOwner": SLUG, "defaultBranchRef": {"name": "main"},
            "pullRequest": {
                "number": number, "headRefName": f"pr-{number}", "headRepository": {"nameWithOwner": SLUG},
                "isCrossRepository": False, "labels": {"totalCount": 0, "nodes": []},
                "headRefOid": served_head or head, "baseRefName": base, "baseRefOid": base_oid,
                "state": state, "isDraft": draft, "body": "ok", "changedFiles": len(pairs),
            },
        }}}))
        return [path for pair in pairs for path in ([pair[1], pair[0]] if pair[1] else [pair[0]])]

    def new_store(self, name: str) -> Path:
        """Another seat's receipt store, `<tmp>/<name>/receipts`, as `scripts/review run` makes it."""
        store = self.tmp / name / "receipts"
        store.mkdir(parents=True, mode=0o755)
        os.chmod(store, 0o755)
        (store / "review-run.index").write_text("")
        return store

    def write_receipt(self, path, sha):
        if self.writer is None:
            ledger = self.ledger
            self.writer = subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", WRITER, str(records.WRITER.parent),
                 ledger.db, str(ledger.temp_roots)],
                cwd=ledger.tmp, env=dict(os.environ, PATH=ledger.path, TMPDIR=str(ledger.lane_tmp)),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
            )
        self.writer.stdin.write(json.dumps([str(path), sha]) + "\n")
        result = json.loads(self.writer.stdout.readline())
        assert result[0] == "written", result

    def record(self, name, doc):
        lane = doc["pr"], doc["lane"]
        prior = self.priors.get(lane)
        current = records.receipt(doc["lane"], doc["round"], doc["reviewed_head"],
                                  prior=prior[:2] if prior else None)
        if prior:
            current["reconcile_base"] = prior[2]
        current.update(doc)
        current.update(result_path=None, result_sha256=None)
        path, sha = self.ledger.publish(name, current)
        self.write_receipt(path, sha)
        self.priors[lane] = name, sha, doc["reviewed_head"]

    def receipt(self, number: int, head: str, paths: list, lane: str, round_number: int = 1,
                store: Path | None = None, *, filesystem=False, **fields) -> None:
        claude = lane == "claude-empirical"
        doc = {
            "lane": lane, "served_model": CLAUDE if claude else SOL, "pr": number, "pr_repo": SLUG,
            "reviewed_head": head,
            "round": round_number, "verdict": "approved", "open_bugs": 0, "result_path": "/dev/null",
            "tier": "guard", "class_claimed": "guard", "class_from_diff": "guard", "class_culprits": [],
            "changed_files_sha256": digest(paths), "requested_model": CLAUDE if claude else SOL_PIN,
            "requested_effort": "high" if claude else None, "requested_thinking": None if claude else "xhigh",
        }
        doc.update(fields)
        if not filesystem:
            self.record(f"pr-{number}-{lane}-r{round_number}", doc)
            return
        store = store or self.store
        path = store / f"pr-{number}-{lane}-r{round_number}" / "review-run.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(doc).encode("utf-8")
        path.write_bytes(data)
        with (store / "review-run.index").open("a", encoding="utf-8") as handle:
            handle.write(receipt_rig.index_line(store, path, data))

    def approve(self, number: int, head: str, paths: list, store: Path | None = None, **fields) -> None:
        self.receipt(number, head, paths, "claude-empirical", store=store, **fields)
        self.receipt(number, head, paths, "sol", store=store, **fields)

    def docs_receipt(self, number: int, head: str, paths: list, lane: str, store: Path) -> None:
        """A docs-tier receipt, as the review runner writes one for a record-only docs change."""
        claude = lane == "claude-empirical"
        self.receipt(number, head, paths, lane, store=store, round_order="enforced", tier="docs",
                     class_claimed="docs", class_from_diff="docs",
                     served_model=SONNET if claude else SOL, requested_model=SONNET if claude else SOL_PIN,
                     requested_effort="medium" if claude else None, requested_thinking=None if claude else "low")

    def member(self, number: int, files: dict, store: Path | None = None, **branch) -> str:
        """A pull request off main's tip, published and approved by both families."""
        head = self.branch(number, files, **branch)
        self.approve(number, head, self.publish(number, head), store=store)
        return head

    def runs(self, items: list) -> None:
        (self.dir / "runs.json").write_text(json.dumps(items))

    def run_list(self) -> list:
        path = self.dir / "runs.json"
        return json.loads(path.read_text()) if path.exists() else []

    # The command.

    def env(self) -> dict:
        return receipt_rig.env(
            self.tmp, PATH=f"{self.bin}:{self.ledger.path}", TRAIN_TEST_DIR=self.dir,
            LEDGER_DB=self.db, REVIEW_GUARD_PATTERNS=None, HOME=self.tmp,
            MERGE_TEST_REAL_GIT=shutil.which("git"), TRAIN_TEST_NUMBER=TRAIN_NUMBER,
            TRAIN_TEST_READY_AT=READY_AT,
        )

    def run(self, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(self.scripts / "train-pr.sh"), *argv], env=self.env(),
                              capture_output=True, text=True)

    def roll_land(self, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(self.scripts / "roll-land.sh"), *argv], env=self.env(),
                              capture_output=True, text=True)

    def form(self, *pairs, receipts=None, scratch=None, flags=()) -> subprocess.CompletedProcess:
        argv = ["form", "--receipts", str(receipts or self.store), "--scratch", str(scratch or self.scratch),
                *flags]
        for item in pairs:
            if not any(flag == "--member-items" and value.startswith(item[0] + "=")
                       for flag, value in zip(flags, flags[1:])):
                argv.extend(default_items(item))
            argv.extend(item)
        return self.run(*argv)

    def train_command(self, command: str, train_id: str, *extra: str) -> subprocess.CompletedProcess:
        return self.run(command, "--receipts", str(self.store), "--scratch", str(self.scratch), train_id, *extra)

    def calls(self) -> list:
        log = self.dir / "gh.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def pr_creates(self) -> list:
        return [call for call in self.calls() if call[:2] == ["pr", "create"]]

    def pushes(self) -> list:
        log = self.dir / "git-push.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def train_refs(self) -> list:
        out = subprocess.run(["git", "--git-dir", str(self.origin), "for-each-ref", "--format=%(refname)",
                              "refs/heads/train/"], capture_output=True, text=True, check=True).stdout
        return out.split()

    def trains(self) -> Path:
        return self.scratch / "trains"

    def manifests(self) -> list:
        return sorted(self.trains().glob("*/train.json")) if self.trains().exists() else []

    def lock(self) -> Path:
        return self.trains() / "open.json"


@pytest.fixture
def rig(tmp_path):
    instance = Rig(tmp_path)
    try:
        yield instance
    finally:
        if instance.writer is not None:
            with instance.writer as writer:
                writer.stdin.close()
                assert writer.wait(timeout=10) == 0


def refused(result, reason: str) -> str:
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    line = receipt_rig.refusal(result, "train-pr")
    assert line.startswith(reason), result.stderr
    return line


def nothing_left(rig) -> None:
    """No push, no pull request, no manifest, no lock, no train branch."""
    assert rig.pushes() == []
    assert rig.pr_creates() == []
    assert rig.manifests() == []
    assert not rig.lock().exists()
    assert rig.train_refs() == []


FORMED = re.compile(
    r"^TRAIN formed: train#(?P<number>[0-9]+) head=(?P<head>[0-9a-f]{40}) tree=(?P<tree>[0-9a-f]{40}) "
    r"members=(?P<members>#[0-9]+(?:,#[0-9]+)*) workflows=(?P<workflows>[^,]+(?:,[^,]+)*)$"
)


def formed(result) -> re.Match:
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    match = FORMED.match(result.stdout.splitlines()[0])
    assert match is not None, result.stdout
    return match


def two_members(rig) -> tuple:
    one = rig.member(11, {"docs/one.md": "one\n"})
    two = rig.member(12, {"notes/two.txt": "two\n"})
    return (url(11), one), (url(12), two)


def octopus_tree(rig, main: str, heads: list) -> str:
    """The tree of merging every head into main with git's own merge, not merge-tree."""
    run_git(rig.repo, "checkout", "-q", "--detach", main)
    run_git(rig.repo, "merge", "-q", "--no-edit", *heads)
    tree = run_git(rig.repo, "rev-parse", "HEAD^{tree}")
    run_git(rig.repo, "checkout", "-q", "main")
    return tree


# F1-F4: shape.

def test_f1_one_member_refuses_count(rig):
    one = rig.member(11, {"docs/one.md": "one\n"})
    refused(rig.form((url(11), one)), "train_member_count: 1 member(s)")
    nothing_left(rig)


def test_f2_seven_members_refuse_count(rig):
    pairs = [(url(number), f"{number:040x}") for number in range(11, 18)]
    refused(rig.form(*pairs), "train_member_count: 7 member(s)")
    nothing_left(rig)


def test_f3_duplicate_member_refuses(rig):
    first, second = two_members(rig)
    refused(rig.form(first, second, second), "train_member_duplicate: #12")
    nothing_left(rig)


def test_f4_two_repositories_refuse(rig):
    first, second = two_members(rig)
    refused(rig.form(first, (url(12, "other/repo"), second[1])), "train_repo_mixed: example/repo other/repo")
    nothing_left(rig)


# F5: one train per receipt store.

def test_f5_open_train_refuses_before_any_read(rig):
    first, second = two_members(rig)
    rig.trains().mkdir(mode=0o700)
    rig.lock().write_text(json.dumps({"id": "20260101T000000Z-abcdef"}))
    refused(rig.form(first, second), "train_already_open: 20260101T000000Z-abcdef")
    assert json.loads(rig.lock().read_text()) == {"id": "20260101T000000Z-abcdef"}
    assert rig.calls() == []
    assert rig.pushes() == [] and rig.manifests() == [] and rig.train_refs() == []
    [side] = rig.trains().glob("*/.lock")
    assert stat.S_IMODE(side.stat().st_mode) == 0o600
    assert stat.S_IMODE(side.parent.stat().st_mode) == 0o700


def test_f5_lock_is_created_exclusively_and_released_on_refusal(rig):
    first, second = two_members(rig)
    (rig.dir / "push-fail").write_text("1")
    refused(rig.form(first, second), "train_branch_push_failed")
    # The lock was held during formation (the store's trains/ exists) and is gone.
    assert rig.trains().is_dir() and not rig.lock().exists()


# F6-F10: each member merges alone today.

def test_f6_member_head_moved_refuses(rig):
    first, _ = two_members(rig)
    older = run_git(rig.repo, "rev-parse", "pr-12~1")
    refused(rig.form(first, (url(12), older)), "train_member_head_moved: #12")
    nothing_left(rig)


@pytest.mark.parametrize("case, reason", [
    ("draft", "pr_is_draft"),
    ("closed", "pr_not_open: state=CLOSED"),
    ("off-default", "pr_base_not_default: baseRefName=release"),
])
def test_f7_member_state_gate_refuses(rig, case, reason):
    first, second = two_members(rig)
    paths = rig.publish(12, second[1], draft=case == "draft", state="CLOSED" if case == "closed" else "OPEN",
                        base="release" if case == "off-default" else "main")
    assert paths == ["notes/two.txt"]
    refused(rig.form(first, second), f"train_member_refused: #12 {reason}")
    nothing_left(rig)


def test_f8_member_with_one_family_refuses_with_the_gate_reason(rig):
    one = rig.member(11, {"docs/one.md": "one\n"})
    rig.branch(12, {"notes/two.txt": "two\n"})
    head = rig.branch(12, {"notes/two.txt": "two, fixed\n"}, start="pr-12", message="fix")
    paths = rig.publish(12, head)
    # A carry candidate: Claude re-reviewed the fix in an enforced round 2;
    # the GPT approval is on a commit that is not on the head's chain.
    elsewhere = "d" * 40
    rig.receipt(12, elsewhere, paths, "claude-empirical", 1, round_order="enforced")
    rig.receipt(12, elsewhere, paths, "sol", 1, round_order="enforced")
    rig.receipt(12, head, paths, "claude-empirical", 2, round_order="enforced")
    line = refused(rig.form((url(11), one), (url(12), head)),
                   "train_member_refused: #12 ")
    assert "receipts_insufficient" in line
    nothing_left(rig)


def stale_member(rig, *, base: str) -> tuple:
    """Member 12 reviewed at A2', then updated with main: A2 = merge(A2', main).

    `base` is main's change: `other` touches another file, `shift` inserts a
    line at the top of the member's file (the hunk moves), `mode` makes the
    member's file executable.
    """
    reviewed = rig.branch(12, {"src/p.txt": TWENTY.replace("line10\n", "line10-pr\n")})
    if base == "shift":
        rig.commit_main({"src/p.txt": "line00-main\n" + TWENTY})
    elif base == "mode":
        run_git(rig.repo, "checkout", "-q", "main")
        (rig.repo / "src/p.txt").chmod(0o755)
        run_git(rig.repo, "update-index", "--chmod=+x", "src/p.txt")
        run_git(rig.repo, "commit", "-q", "-m", "make the member's file executable")
        run_git(rig.repo, "push", "-q", "origin", "main")
    elif base == "other":
        rig.commit_main({"base.txt": "base updated\n"})
    else:
        raise AssertionError(base)
    head = rig.merge_main_into(12)
    paths = rig.publish(12, head)
    rig.approve(12, reviewed, paths)
    return reviewed, head


def test_f9_stale_member_whose_receipts_carry_forms(rig):
    reviewed, head = stale_member(rig, base="other")
    one = rig.member(11, {"docs/one.md": "one\n"})
    match = formed(rig.form((url(11), one), (url(12), head)))
    manifest = json.loads(rig.manifests()[0].read_text())
    assert [member["pr"] for member in manifest["members"]] == [11, 12]
    assert manifest["members"][1]["head"] == head
    assert manifest["members"][1]["approved_head"] == reviewed
    assert manifest["members"][0]["approved_head"] == one
    assert manifest["members"][1]["files"] == ["src/p.txt"]
    assert manifest["final_tree"] == match["tree"] == octopus_tree(rig, rig.main(), [one, head])


def test_f10_stale_member_whose_base_update_touched_its_path_refuses(rig):
    # A base mode change on the member's file is outside rule (B)'s hunk grammar.
    _, head = stale_member(rig, base="mode")
    one = rig.member(11, {"docs/one.md": "one\n"})
    refused(rig.form((url(11), one), (url(12), head)), "train_member_refused: #12 unrelated_update_refused: c ")
    nothing_left(rig)


def test_f10b_stale_member_whose_base_update_only_moved_its_hunk_forms(rig):
    # Rule (B)'s hunk proof: main's line above the member's hunk moves it and
    # touches nothing else, so the receipts carry and the member forms.
    reviewed, head = stale_member(rig, base="shift")
    one = rig.member(11, {"docs/one.md": "one\n"})
    formed(rig.form((url(11), one), (url(12), head)))
    manifest = json.loads(rig.manifests()[0].read_text())
    assert manifest["members"][1]["head"] == head
    assert manifest["members"][1]["approved_head"] == reviewed


# F11-F16: disjointness, size, solo paths.

def test_f11_members_sharing_a_path_refuse(rig):
    one = rig.member(11, {"README.md": "readme one\n"})
    two = rig.member(12, {"README.md": "readme two\n", "notes/two.txt": "two\n"})
    refused(rig.form((url(11), one), (url(12), two)), "train_members_overlap: #11 #12 README.md")
    nothing_left(rig)


def test_f11_members_sharing_only_a_file_name_form(rig):
    one = rig.member(11, {"a/README.md": "a\n"})
    two = rig.member(12, {"b/README.md": "b\n"})
    formed(rig.form((url(11), one), (url(12), two)))


def test_f12_a_rename_overlaps_at_its_old_path(rig):
    one = rig.member(11, {}, renames=[("x", "y")])
    two = rig.member(12, {"x": "x changed\n"})
    refused(rig.form((url(11), one), (url(12), two)), "train_members_overlap: #11 #12 x")
    nothing_left(rig)


def test_f13_main_touching_a_member_path_since_its_merge_base_refuses(rig):
    head = rig.branch(12, {"docs/two.md": TWENTY.replace("line02\n", "line02-pr\n")})
    rig.commit_main({"docs/two.md": TWENTY.replace("line20\n", "line20-main\n")})
    # GitHub's baseRefOid is main's tip; the merge-base is the older commit.
    rig.approve(12, head, rig.publish(12, head, base_oid=rig.main()))
    one = rig.member(11, {"docs/one.md": "one\n"})
    refused(rig.form((url(11), one), (url(12), head)), "train_main_touches_member: #12 docs/two.md")
    nothing_left(rig)


def test_f14_union_at_the_cap_refuses(rig):
    heads = []
    for number in (11, 12, 13):
        files = {f"bulk{number}/f{index:03d}.txt": f"{index}\n" for index in range(100)}
        heads.append((url(number), rig.member(number, files)))
    refused(rig.form(*heads), "train_files_capped: the members change 300 paths")
    nothing_left(rig)


def test_f15_member_touching_the_merge_gate_refuses(rig):
    one = rig.member(11, {"scripts/merge-pr.sh": "#!/bin/sh\n"})
    two = rig.member(12, {"notes/two.txt": "two\n"})
    refused(rig.form((url(11), one), (url(12), two)), "train_member_solo_path: #11 scripts/merge-pr.sh")
    nothing_left(rig)


def test_f15_member_touching_the_decisions_reader_refuses(rig):
    # merge-pr.sh runs this reader on the decisions it merges, so it rides alone as the gate does.
    one = rig.member(11, {"notes/one.txt": "one\n"})
    two = rig.member(12, {"scripts/merge_pr_decisions.py": "x = 1\n"})
    refused(rig.form((url(11), one), (url(12), two)), "train_member_solo_path: #12 scripts/merge_pr_decisions.py")
    nothing_left(rig)


@pytest.mark.parametrize("script", ["train_pr.py", "train_lock.py"])
def test_f15_member_touching_the_train_logic_refuses(rig, script):
    one = rig.member(11, {"notes/one.txt": "one\n"})
    two = rig.member(12, {f"scripts/{script}": "print(1)\n"})
    refused(rig.form((url(11), one), (url(12), two)), f"train_member_solo_path: #12 scripts/{script}")
    nothing_left(rig)


def test_f15_member_touching_the_guard_table_refuses(rig):
    # guard-paths.json is the review-tier table the merge gate reads.
    one = rig.member(11, {"notes/one.txt": "one\n"})
    two = rig.member(12, {"guard-paths.json": "{}\n"})
    refused(rig.form((url(11), one), (url(12), two)), "train_member_solo_path: #12 guard-paths.json")
    nothing_left(rig)


def test_f15_member_touching_a_guard_table_part_file_refuses(rig):
    one = rig.member(11, {"notes/one.txt": "one\n"})
    two = rig.member(12, {"guard-paths.d/example-only.json": "{}\n"})
    refused(rig.form((url(11), one), (url(12), two)),
            "train_member_solo_path: #12 guard-paths.d/example-only.json")
    nothing_left(rig)


def test_f15_member_touching_the_receipt_lane_floor_refuses(rig):
    one = rig.member(11, {"notes/one.txt": "one\n"})
    two = rig.member(12, {"scripts/receipt-lane-folders.txt": ".omp\n"})
    refused(rig.form((url(11), one), (url(12), two)),
            "train_member_solo_path: #12 scripts/receipt-lane-folders.txt")
    nothing_left(rig)


def test_f15_member_touching_the_inventory_parsers_import_refuses(rig):
    # check-suite-inventory.py imports it, and the certificate's workflow and
    # job reads go through that parser.
    one = rig.member(11, {"notes/one.txt": "one\n"})
    two = rig.member(12, {"scripts/ci/suite_exemptions.py": "x = 1\n"})
    refused(rig.form((url(11), one), (url(12), two)), "train_member_solo_path: #12 scripts/ci/suite_exemptions.py")
    nothing_left(rig)


@pytest.mark.parametrize("path", ["scripts/ci/run-suite.sh", ".github/actions/certificate/action.yml"])
def test_f15_member_touching_the_certificates_ci_machinery_refuses(rig, path):
    # The suite runner every CI step runs through, and a local action a
    # workflow can use: each defines how the train's certificate succeeds.
    one = rig.member(11, {"notes/one.txt": "one\n"})
    two = rig.member(12, {path: "x\n"})
    refused(rig.form((url(11), one), (url(12), two)), f"train_member_solo_path: #12 {path}")
    nothing_left(rig)


def test_f16_member_touching_a_nested_workflow_refuses(rig):
    one = rig.member(11, {"docs/one.md": "one\n"})
    two = rig.member(12, {"notes/two.txt": "two\n"})
    three = rig.member(13, {".github/workflows/sub/x.yml": "name: x\n"})
    refused(rig.form((url(11), one), (url(12), two), (url(13), three)),
            "train_member_solo_path: #13 .github/workflows/sub/x.yml")
    nothing_left(rig)


# F17-F19: candidate trees.

def test_f17_candidate_conflict_refuses(rig):
    one = rig.member(11, {"dir/x": "x\n"})
    two = rig.member(12, {"dir": "file\n"})
    line = refused(rig.form((url(11), one), (url(12), two)), "train_candidate_conflict: #12 ")
    assert "CONFLICT" in line
    nothing_left(rig)


def test_f18_candidate_tree_with_another_path_refuses(rig):
    first, second = two_members(rig)
    (rig.dir / "merge-tree-extra").write_text(second[1])
    refused(rig.form(first, second), "train_member_tree_paths: #12 ")
    nothing_left(rig)


def test_f19_candidate_with_another_patch_refuses(rig):
    first, second = two_members(rig)
    # The same path, changed by whitespace only: a stable patch-id cannot see it.
    (rig.dir / "merge-tree-whitespace").write_text(f"{second[1]} notes/two.txt")
    refused(rig.form(first, second), "train_member_patch_id: #12 ")
    nothing_left(rig)


# F20-F23: what formation makes.

def three_members(rig) -> list:
    return [
        (url(11), rig.member(11, {"docs/one.md": "one\n"})),
        (url(12), rig.member(12, {"notes/two.txt": "two\n"}, deletes=["base.txt"])),
        (url(13), rig.member(13, {"src/three.py": "print(3)\n"})),
    ]


def test_f20_train_head_has_one_parent_main_and_the_final_tree(rig):
    members = three_members(rig)
    main = rig.main()
    match = formed(rig.form(*members))
    refs = rig.train_refs()
    assert len(refs) == 1 and refs[0].startswith("refs/heads/train/")
    head = subprocess.run(["git", "--git-dir", str(rig.origin), "rev-parse", refs[0]],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert head == match["head"]
    raw = subprocess.run(["git", "--git-dir", str(rig.origin), "cat-file", "commit", head],
                         capture_output=True, text=True, check=True).stdout
    header, message = raw.split("\n\n", 1)
    parents = [line.split()[1] for line in header.splitlines() if line.startswith("parent ")]
    tree = [line.split()[1] for line in header.splitlines() if line.startswith("tree ")]
    assert parents == [main]
    assert tree == [match["tree"]] == [octopus_tree(rig, main, [sha for _, sha in members])]
    assert message.splitlines() == [
        "train: #11 #12 #13",
        "",
        "Train-Members: " + " ".join(f"{u} {s}" for u, s in members),
        "Train-Stores: " + " ".join(f"#{number}={store_digest(rig.store)}:{sha}"
                                    for number, (_, sha) in zip((11, 12, 13), members)),
        f"Train-Home-Store: {store_digest(rig.store)}",
    ]


def store_digest(store) -> str:
    """A store's Train-Stores token, computed here: sha256 of its resolved path."""
    return hashlib.sha256(os.path.realpath(store).encode("utf-8")).hexdigest()


def train_log(rig) -> str:
    log = rig.scratch / "trains.log"
    return log.read_text() if log.exists() else ""


def formation_record(rig) -> tuple:
    """The one record a formation wrote: (train id, its doc)."""
    [path] = rig.manifests()
    return path.parent.name, json.loads(path.read_text())


def lookups(rig, train_id: str) -> list:
    calls = [call for call in rig.calls() if call[:2] == ["pr", "list"]]
    assert all(call == ["pr", "list", "--repo", SLUG, "--head", f"train/{train_id}", "--state", "open",
                        "--json", "number,url,headRepositoryOwner,headRepository"] for call in calls), calls
    return calls


def listing(number: int, owner: str = "example", name: str = "repo") -> dict:
    """One open pull request as `gh pr list --json number,url,headRepositoryOwner,headRepository` prints it."""
    return {"number": number, "url": url(number), "headRepositoryOwner": {"id": "U_1", "login": owner},
            "headRepository": {"id": "R_1", "name": name}}


def closes(rig) -> list:
    return [call[2] for call in rig.calls() if call[:2] == ["pr", "close"]]


def test_f21_refused_push_is_recorded_as_an_abort(rig):
    first, second = two_members(rig)
    (rig.dir / "push-fail").write_text("1")
    refused(rig.form(first, second), "train_branch_push_failed: refs/heads/train/")
    train_id, doc = formation_record(rig)
    # The push names the record's branch and refuses a ref that already exists.
    assert len(rig.pushes()) == 1
    assert f"--force-with-lease=refs/heads/train/{train_id}:" in rig.pushes()[0]
    assert rig.pr_creates() == []
    assert doc["state"] == "aborted" and doc["abort_reason"] == "train_branch_push_failed"
    assert doc["branch"] == f"train/{train_id}" and "train_pr" not in doc and "formed_at" not in doc
    # The lookup ran though the push failed; it found nothing to close.
    assert len(lookups(rig, train_id)) == 1 and closes(rig) == []
    assert rig.train_refs() == [] and not rig.lock().exists()
    assert train_log(rig) == f"train-pr: train #0 {train_id} aborted reason=train_branch_push_failed landed=0/2\n"


def test_f22_refused_pull_request_is_recorded_as_an_abort_and_deletes_the_recorded_branch(rig):
    first, second = two_members(rig)
    (rig.dir / "pr-create-fail").write_text("1")
    refused(rig.form(first, second), "train_pr_create_failed: could not add label")
    train_id, doc = formation_record(rig)
    assert len(rig.pr_creates()) == 1
    pushes = rig.pushes()
    assert len(pushes) == 2 and "--delete" in pushes[1] and f"refs/heads/train/{train_id}" in pushes[1]
    assert rig.train_refs() == []
    assert doc["state"] == "aborted" and doc["abort_reason"] == "train_pr_create_failed"
    assert doc["branch"] == f"train/{train_id}" and "train_pr" not in doc
    assert len(lookups(rig, train_id)) == 1 and closes(rig) == []
    assert not rig.lock().exists()
    assert train_log(rig) == f"train-pr: train #0 {train_id} aborted reason=train_pr_create_failed landed=0/2\n"


def test_f22_crash_between_push_and_create_is_aborted_later(rig):
    first, second = two_members(rig)
    (rig.dir / "pr-create-kill").write_text("1")
    result = rig.form(first, second)
    assert result.returncode == -9, (result.returncode, result.stdout, result.stderr)
    # SIGKILL runs no rollback: the lock, the pending record naming the branch, the branch.
    train_id, doc = formation_record(rig)
    assert rig.lock().exists()
    assert doc["state"] == "pending" and doc["branch"] == f"train/{train_id}" and "train_pr" not in doc
    assert rig.train_refs() == [f"refs/heads/train/{train_id}"]
    (rig.dir / "pr-create-kill").unlink()
    mark = len(rig.calls())
    result = rig.train_command("abort", train_id, "--reason", "formation_interrupted")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["TRAIN aborted: train#0 reason=formation_interrupted landed=none"]
    assert [call[:2] for call in rig.calls()[mark:]] == [["pr", "list"]]
    assert rig.train_refs() == [] and "--delete" in rig.pushes()[-1]
    _, after = formation_record(rig)
    assert after["state"] == "aborted" and after["abort_reason"] == "formation_interrupted"
    assert "train_pr" not in after and not rig.lock().exists()
    assert train_log(rig) == f"train-pr: train #0 {train_id} aborted reason=formation_interrupted landed=0/2\n"


def test_f22_created_pull_request_with_unparsed_output_is_closed(rig):
    first, second = two_members(rig)
    (rig.dir / "pr-create-two-urls").write_text("1")
    (rig.dir / "pr-list.json").write_text(json.dumps([listing(TRAIN_NUMBER)]))
    refused(rig.form(first, second), "train_pr_create_failed: gh printed no single pull request URL")
    train_id, doc = formation_record(rig)
    assert len(lookups(rig, train_id)) == 1 and closes(rig) == [TRAIN_URL]
    assert rig.train_refs() == [] and not rig.lock().exists()
    assert doc["state"] == "aborted" and doc["abort_reason"] == "train_pr_create_failed"
    assert doc["train_pr"] == TRAIN_NUMBER and doc["train_url"] == TRAIN_URL and "formed_at" not in doc
    assert train_log(rig) == f"train-pr: train #90 {train_id} aborted reason=train_pr_create_failed landed=0/2\n"


@pytest.mark.parametrize("listed", [
    [dict(listing(TRAIN_NUMBER), url="https://github.com/other/repo/pull/90")],
    [dict(listing(TRAIN_NUMBER), number="90")],
    [listing(0)],
    [dict(listing(TRAIN_NUMBER), state="OPEN")],
    listing(TRAIN_NUMBER),
    # The head repository fields missing, or not in gh's shape.
    [{"number": TRAIN_NUMBER, "url": TRAIN_URL}],
    [dict(listing(TRAIN_NUMBER), headRepositoryOwner={"id": "U_1"})],
    [dict(listing(TRAIN_NUMBER), headRepository="repo")],
])
def test_a_lookup_not_in_gh_grammar_keeps_the_lock_and_the_pending_record(rig, listed):
    first, second = two_members(rig)
    (rig.dir / "pr-create-two-urls").write_text("1")
    (rig.dir / "pr-list.json").write_text(json.dumps(listed))
    result = rig.form(first, second)
    assert result.returncode == 3, (result.returncode, result.stdout, result.stderr)
    assert "train-pr: rollback_failed: train_pr_lookup_failed: gh pr list returned " in result.stderr
    assert "train-pr: refused: train_pr_create_failed: " in result.stderr
    train_id, doc = formation_record(rig)
    assert doc["state"] == "pending" and rig.lock().exists()
    assert closes(rig) == [] and rig.train_refs() == [f"refs/heads/train/{train_id}"]
    assert train_log(rig) == ""
    # Once gh answers in its grammar, abort finishes the same steps.
    (rig.dir / "pr-list.json").write_text(json.dumps([listing(TRAIN_NUMBER)]))
    result = rig.train_command("abort", train_id, "--reason", "formation_interrupted")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["TRAIN aborted: train#90 reason=formation_interrupted landed=none"]
    assert closes(rig) == [TRAIN_URL] and rig.train_refs() == [] and not rig.lock().exists()


# Isolated from the test process and its children. Replace once per requested
# file, not once per GraphQL read (admission can read a member again).
MARKER_PROBE = r'''
import json, os, signal, subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import train_pr

marker, count, case = Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
trace = dict(opens=[], closes=[], reads=[], replacements=[], collisions=[], records=[], inherited=[], rollback=[])
creator = original = None
temporary = set()
real_open, real_close, real_stat, real_lstat = os.open, os.close, os.fstat, os.lstat
real_popen, read, write = subprocess.Popen, train_pr.read_state, train_pr.replace_record
rollback = train_pr.Formation.rollback


def identity(status):
    return [status.st_dev, status.st_ino]


def opened(path, flags, *args, **kwargs):
    global creator, original
    fd = real_open(path, flags, *args, **kwargs)
    if path == str(marker) and flags & os.O_CREAT:
        creator, original = fd, real_stat(fd)
        trace["opens"].append([fd, identity(original), os.get_inheritable(fd)])
    if isinstance(path, str) and path.startswith(".train.json.") and flags & os.O_CREAT:
        temporary.add(fd)
    return fd


def closed(fd):
    global creator
    real_close(fd)
    temporary.discard(fd)
    if fd == creator:
        trace["closes"].append(fd)
        creator = None


def popen(*args, **kwargs):
    if creator is not None and (os.get_inheritable(creator) or creator in kwargs.get("pass_fds", ())):
        trace["inherited"].append(creator)
    return real_popen(*args, **kwargs)


def replace():
    spare = marker.with_suffix(".new")
    trace["content"] = marker.read_text()
    for _ in range(count):
        before = identity(marker.stat())
        spare.write_bytes(marker.read_bytes())
        os.replace(spare, marker)
        pinned = creator is not None
        if pinned:
            assert os.path.samestat(real_stat(creator), original)
        trace["replacements"].append([before, identity(marker.stat()), pinned])


def read_state(owner, name, number):
    state = read(owner, name, number)
    first = number not in trace["reads"]
    trace["reads"].append(number)
    if number == 12 and first:
        if case != "pending" and count:
            replace()
        if case == "symlink":
            moved = marker.with_suffix(".moved")
            marker.rename(moved)
            marker.symlink_to(moved)
        if case == "missing":
            marker.unlink()
        if case in ("interrupt", "release-stat", "remove"):
            signal.raise_signal(signal.SIGINT)
    return state


def observed(path, *args, **kwargs):
    status = real_lstat(path, *args, **kwargs)
    if path == str(marker):
        if case == "observe" and not trace.get("failed"):
            trace["failed"] = True
            raise OSError("cannot observe marker")
        changes = trace["replacements"]
        # A -> B unlinked A. Only model recycling at B -> A' if the
        # creating open had already ended when A' was allocated.
        if (case in ("recycle", "interrupt") and len(changes) == 2
                and changes[0][0] == identity(original) and trace["closes"] and not changes[1][2]
                and identity(status) == changes[1][1]):
            trace["collisions"].append(identity(status))
            return original
    return status


def replace_record(guard, data, identity):
    written = write(guard, data, identity)
    assert not temporary
    trace["records"].append([json.loads(data)["state"], creator is not None])
    if identity is None and case == "pending":
        replace()
    return written


def rollback_formation(*args):
    failures = rollback(*args)
    trace["rollback"].append(creator is not None)
    return failures


def fail_on_creator(operation):
    def attempt(fd, *args):
        if fd == creator:
            if case in ("release-stat", "check-stat") and not trace["reads"]:
                return operation(fd, *args)
            raise OSError("marker " + case)
        return operation(fd, *args)
    return attempt


def unlink(path, *args, **kwargs):
    if path == str(marker):
        raise OSError("marker remove")
    return real_unlink(path, *args, **kwargs)


os.open, os.close, os.lstat = opened, closed, observed
subprocess.Popen = popen
train_pr.read_state, train_pr.replace_record = read_state, replace_record
train_pr.Formation.rollback = rollback_formation
if case in ("write", "fsync", "fstat"):
    setattr(os, case, fail_on_creator(getattr(os, case)))
if case in ("release-stat", "check-stat"):
    os.fstat = fail_on_creator(real_stat)
if case == "remove":
    real_unlink, os.unlink = os.unlink, unlink
try:
    sys.exit(train_pr.main(sys.argv[5:]))
finally:
    Path("trace.json").write_text(json.dumps(trace))
'''


def marker_probe(rig, count, case):
    first, second = two_members(rig)
    harness = rig.tmp / "marker.py"
    harness.write_text(MARKER_PROBE)
    argv = ["form", "--receipts", str(rig.store), "--scratch", str(rig.scratch),
            *default_items(first, second), *first, *second]
    result = subprocess.run(["python3", "-I", "-B", str(harness), str(rig.scripts), str(rig.lock()),
                             str(count), case, *argv], cwd=rig.tmp, env=rig.env(), capture_output=True, text=True)
    trace = json.loads((rig.tmp / "trace.json").read_text())
    print({key: value for key, value in trace.items() if key != "content"},
          [arg for call in rig.calls() if call[:2] == ["api", "graphql"] for arg in call if arg.startswith("number=")])
    [(fd, original, inheritable)] = trace["opens"]
    assert not inheritable and not trace["inherited"]
    assert trace["closes"] == [fd]
    changes = trace["replacements"]
    assert len(changes) == count
    previous = original
    for before, after, pinned in changes:
        assert before == previous and before != after
        previous = after
    return result, trace


def assert_replacement(rig, trace):
    status = rig.lock().lstat()
    assert [status.st_dev, status.st_ino] == trace["replacements"][-1][1]
    assert rig.lock().read_bytes() == trace["content"].encode()
    assert all(pinned for _, _, pinned in trace["replacements"])
    assert trace["collisions"] == []


def lost_before_pending(rig, result):
    assert refused(result, "train_lock_lost: ") == f"train_lock_lost: {rig.lock()} no longer names this formation"
    assert rig.pushes() == [] and rig.pr_creates() == [] and rig.manifests() == []
    assert rig.train_refs() == []


def test_form_refuses_a_lost_lock_before_the_push(rig):
    result, trace = marker_probe(rig, 1, "replace")
    lost_before_pending(rig, result)
    assert_replacement(rig, trace)


@pytest.mark.parametrize("case", ["replace", "recycle"])
def test_form_refuses_two_marker_replacements(rig, case):
    result, trace = marker_probe(rig, 2, case)
    assert trace["reads"][:2] == [11, 12]
    lost_before_pending(rig, result)
    assert_replacement(rig, trace)


def test_form_keeps_marker_until_formed(rig):
    result, trace = marker_probe(rig, 0, "success")
    formed(result)
    assert trace["records"] == [["pending", True], ["formed", True]]
    status = rig.lock().lstat()
    assert [status.st_dev, status.st_ino] == trace["opens"][0][1]


@pytest.mark.parametrize("case", ["missing", "observe", "check-stat", "symlink"])
def test_form_cannot_verify_marker(rig, case):
    result, _ = marker_probe(rig, 0, case)
    lost_before_pending(rig, result)
    assert rig.lock().exists() == (case != "missing")
    assert rig.lock().is_symlink() == (case == "symlink")


@pytest.mark.parametrize("case", ["write", "fsync", "fstat"])
def test_form_closes_failed_marker_writer(rig, case):
    result, _ = marker_probe(rig, 0, case)
    assert refused(result, "train_lock_unavailable: ").endswith(f": marker {case}")
    assert not rig.calls() and not rig.manifests()


def test_interrupted_form_leaves_recycled_replacement(rig):
    result, trace = marker_probe(rig, 2, "interrupt")
    refused(result, "train_internal_error: Interrupted: signal ")
    assert_replacement(rig, trace)
    assert trace["rollback"] == [True]
    assert not rig.manifests() and not rig.pushes() and not rig.pr_creates() and not rig.train_refs()


@pytest.mark.parametrize("case", ["release-stat", "remove"])
def test_form_closes_marker_after_rollback_failure(rig, case):
    result, trace = marker_probe(rig, 0, case)
    assert trace["rollback"] == [True]
    assert result.returncode == 3, result.stderr
    assert f"train-pr: rollback_failed: train_lock_remove_failed: {rig.lock()}: marker {case}" in result.stderr
    assert rig.lock().exists()


def test_a_forks_pull_request_on_a_branch_of_the_same_name_is_not_closed(rig):
    first, second = two_members(rig)
    (rig.dir / "pr-create-two-urls").write_text("1")
    # `--head` matches a branch name: a fork's train/<id>, and a deleted
    # fork's, are listed beside the train's own pull request.
    deleted = dict(listing(96), headRepositoryOwner=None, headRepository=None)
    (rig.dir / "pr-list.json").write_text(json.dumps([listing(TRAIN_NUMBER), listing(95, owner="someone"), deleted]))
    refused(rig.form(first, second), "train_pr_create_failed: gh printed no single pull request URL")
    train_id, doc = formation_record(rig)
    assert len(lookups(rig, train_id)) == 1 and closes(rig) == [TRAIN_URL]
    assert doc["state"] == "aborted" and doc["train_pr"] == TRAIN_NUMBER and doc["train_url"] == TRAIN_URL
    assert train_log(rig) == f"train-pr: train #90 {train_id} aborted reason=train_pr_create_failed landed=0/2\n"


# The lock is checked again after the pending record, after the branch write
# and after the pull request; each refusal is the formation abort, and the
# replacement lock, not this formation's, stays.

def lost_lock_abort(rig, result, number: int) -> tuple:
    """A formation that lost its lock after its pending record: refused, aborted, the replacement kept."""
    refused(result, "train_lock_lost: ")
    assert "rollback_failed" not in result.stderr
    train_id, doc = formation_record(rig)
    assert doc["state"] == "aborted" and doc["abort_reason"] == "train_lock_lost" and "formed_at" not in doc
    assert len(lookups(rig, train_id)) == 1 and rig.train_refs() == []
    assert rig.lock().exists() and json.loads(rig.lock().read_text())["id"] == train_id
    assert train_log(rig) == f"train-pr: train #{number} {train_id} aborted reason=train_lock_lost landed=0/2\n"
    # The replacement names the finished train: abort releases it.
    released = rig.train_command("abort", train_id, "--reason", "formation_interrupted")
    assert released.stdout.splitlines() == [f"TRAIN released: {train_id} (aborted)"], released.stderr
    assert not rig.lock().exists()
    return train_id, doc


def test_form_refuses_a_lock_lost_after_the_pending_record_before_the_push(rig):
    result, trace = marker_probe(rig, 1, "pending")
    assert_replacement(rig, trace)
    assert trace["rollback"] == [True]
    lost_lock_abort(rig, result, 0)
    assert rig.pushes() == [] and rig.pr_creates() == [] and closes(rig) == []


def test_form_refuses_a_lock_lost_during_the_push_before_the_pull_request(rig):
    first, second = two_members(rig)
    (rig.dir / "push-replace-lock").write_text("1")
    result = rig.form(first, second)
    pushes = rig.pushes()
    train_id, _ = lost_lock_abort(rig, result, 0)
    assert len(pushes) == 2 and "--delete" in pushes[1] and f"refs/heads/train/{train_id}" in pushes[1]
    assert rig.pr_creates() == [] and closes(rig) == []


def test_form_refuses_a_lock_lost_during_the_pull_request_before_the_formed_write(rig):
    first, second = two_members(rig)
    (rig.dir / "pr-create-replace-lock").write_text("1")
    result = rig.form(first, second)
    _, doc = lost_lock_abort(rig, result, TRAIN_NUMBER)
    assert len(rig.pr_creates()) == 1 and closes(rig) == [TRAIN_URL]
    assert doc["train_pr"] == TRAIN_NUMBER and doc["train_url"] == TRAIN_URL
    assert "--delete" in rig.pushes()[-1]


def test_abort_during_formation_reads_is_busy_before_the_pending_record(rig):
    first, second = two_members(rig)
    (rig.dir / "abort-during-read").write_text("12")
    result = rig.form(first, second)
    formed(result)
    code, line = nested_abort(rig, "abort-during-read")
    assert code == "2" and "train_manifest_busy:" in line, line
    assert rig.lock().exists() and len(rig.train_refs()) == 1


def external_abort_during_push(rig, *flags: str):
    (rig.dir / "external-abort").touch()
    first, second = two_members(rig)
    (rig.dir / "push-abort-first").write_text("1")
    for name in flags:
        (rig.dir / name).write_text("1")
    result = rig.form(first, second)
    [code, line] = (rig.dir / "push-abort-first.out").read_text().splitlines()
    assert code == "2" and "train_manifest_busy:" in line, line
    train_id, doc = formation_record(rig)
    return result, train_id, doc


def test_abort_during_push_is_busy_then_retry_cleans_the_recorded_branch(rig):
    (rig.dir / "push-abort-first").touch()
    train = Formed(rig, list(two_members(rig)))
    code, line = nested_abort(rig, "push-abort-first")
    assert code == "2" and "train_manifest_busy:" in line, line
    assert rig.train_refs() == [f"refs/heads/train/{train.id}"] and not train_log(rig)
    result = train.abort("formation_interrupted")
    assert result.returncode == 0, result.stderr
    train_id, doc = formation_record(rig)
    pushes = rig.pushes()
    assert len(pushes) == 2 and "--delete" not in pushes[0]
    assert "--delete" in pushes[1] and f"refs/heads/train/{train_id}" in pushes[1]
    listed = rig.origin_git("ls-remote", str(rig.origin), f"refs/heads/train/{train_id}")
    assert listed == "" and rig.train_refs() == []
    assert doc["state"] == "aborted" and doc["abort_reason"] == "formation_interrupted"
    assert not rig.lock().exists() and len(rig.pr_creates()) == 1
    assert train_log(rig) == f"train-pr: train #90 {train_id} aborted reason=formation_interrupted landed=0/2\n"


def test_a_branch_the_record_does_not_name_is_kept_and_printed(rig):
    # Another train/ branch on origin, and the record, after the abort, names it.
    rig.origin_git("update-ref", "refs/heads/train/someone-else", rig.origin_main())
    (rig.dir / "push-abort-renames").write_text("train/someone-else\n")
    result, train_id, doc = external_abort_during_push(rig)
    refused(result, "train_lock_lost: ")
    assert doc["branch"] == "train/someone-else" and doc["state"] == "aborted"
    assert "rollback_failed" not in result.stderr
    assert (f"train-pr: rollback_branch_kept: refs/heads/train/{train_id}: the record names "
            f"train/someone-else, not train/{train_id}; not deleted") in result.stderr.splitlines()
    # Neither branch is deleted: no delete push at all.
    assert [push for push in rig.pushes() if "--delete" in push] == []
    assert rig.train_refs() == [f"refs/heads/train/{train_id}", "refs/heads/train/someone-else"]
    assert train_log(rig) == f"train-pr: train #0 {train_id} aborted reason=formation_interrupted landed=0/2\n"


LS_REMOTE_FAILED = ("fatal: unable to access 'https://github.com/example/repo.git/': "
                    "Could not resolve host")
DELETE_REFUSED = "remote: Permission to example/repo.git denied to deploy key"


def test_a_failing_ls_remote_after_the_push_is_a_rollback_failure(rig):
    result, train_id, doc = external_abort_during_push(rig, "push-abort-arms-ls-remote-fail")
    assert result.returncode == 3, (result.returncode, result.stdout, result.stderr)
    ref = f"refs/heads/train/{train_id}"
    # A read failure on an aborted record: no delete (the branch's state is
    # unknown) and no verb (none applies to an aborted record), only the read.
    [line] = [line for line in result.stderr.splitlines() if "train_branch_delete_failed" in line]
    assert line == (f"train-pr: rollback_failed: train_branch_delete_failed: {ref}: {LS_REMOTE_FAILED}; "
                    f"check that {REPOSITORY} is reachable, then read the branch: "
                    f"git ls-remote {REPOSITORY} {ref}")
    assert "train-pr: refused: train_lock_lost: " in result.stderr
    # Never a silent pass: the branch is still there, and said so.
    assert rig.train_refs() == [f"refs/heads/train/{train_id}"]
    assert [push for push in rig.pushes() if "--delete" in push] == []
    assert doc["state"] == "aborted"
    assert train_log(rig) == f"train-pr: train #0 {train_id} aborted reason=formation_interrupted landed=0/2\n"


def test_a_delete_that_loses_a_race_is_no_failure_once_ls_remote_confirms_the_branch_gone(rig):
    train = Formed(rig, list(two_members(rig)))
    (rig.dir / "delete-races").write_text("1")
    result = train.abort("ci_red")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["TRAIN aborted: train#90 reason=ci_red landed=none"]
    assert "--delete" in rig.pushes()[-1] and rig.train_refs() == []
    assert train.doc()["state"] == "aborted" and not rig.lock().exists()


# A branch delete that fails names the next step after `; `, valid at its
# site; the prefix `train_branch_delete_failed: <ref>: <detail>` and the exit
# code stay as they were.

def failing_delete_train(rig, case: str):
    """A train whose `case` verb reaches the branch delete: (train, verb, extra words)."""
    if case == "close":
        return all_landed(rig), "close", []
    train = Formed(rig, list(two_members(rig)))
    if case == "abort-pending":
        as_pending(train)
        return train, "abort", ["--reason", "formation_interrupted"]
    return train, "abort", ["--reason", "ci_red"]


def run_verb(train, verb: str, extra: list) -> subprocess.CompletedProcess:
    train.mark = len(train.rig.calls())
    return train.rig.train_command(verb, train.id, *extra)


def printed_command(rig, verb: str, train_id: str, extra: list) -> list:
    return [str(rig.scripts / "train-pr.sh"), verb, "--receipts", str(rig.store), "--scratch", str(rig.scratch),
            train_id, *extra]


@pytest.mark.parametrize("case", ["close", "abort", "abort-pending"])
def test_a_refused_delete_names_the_hand_delete_and_the_same_verb_again(rig, case):
    train, verb, extra = failing_delete_train(rig, case)
    before = train.path.read_bytes()
    (rig.dir / "delete-fail").write_text("1")
    result = run_verb(train, verb, extra)
    ref = f"refs/heads/train/{train.id}"
    line = refused(result, f"train_branch_delete_failed: {ref}: {DELETE_REFUSED}; ")
    command = printed_command(rig, verb, train.id, extra)
    # The record's repository URL, never `origin`; then the same verb, by absolute path.
    assert line == (f"train_branch_delete_failed: {ref}: {DELETE_REFUSED}; "
                    f"git push {REPOSITORY} --delete {ref} then run {verb} again: {shlex.join(command)}")
    delete, rerun = line.split("; ", 1)[1].split(f" then run {verb} again: ")
    assert shlex.split(delete) == ["git", "push", REPOSITORY, "--delete", ref]
    words = runnable(rig, rerun)
    assert words == command
    # Nothing finished: the record, the lock and the branch stay.
    assert train.path.read_bytes() == before and rig.lock().exists()
    assert rig.train_refs() == [ref]
    # The owner runs the two lines as printed: the delete in a clone (git push
    # needs a repository to run in), the verb from any directory. The verb
    # skips the done steps (the closed pull request, the deleted branch).
    (rig.dir / "delete-fail").unlink()
    elsewhere = rig.tmp / "elsewhere"
    elsewhere.mkdir()
    deleted = subprocess.run(shlex.split(delete), env=rig.env(), cwd=rig.repo, capture_output=True, text=True)
    assert deleted.returncode == 0, deleted.stderr
    assert rig.train_refs() == []
    pushes = len(rig.pushes())
    done = subprocess.run(words, env=rig.env(), cwd=elsewhere, capture_output=True, text=True)
    assert done.returncode == 0, (done.stdout, done.stderr)
    expected = {
        "close": f"TRAIN closed: train#90 landed=#11,#12,#13 tree={train.doc()['final_tree']}",
        "abort": "TRAIN aborted: train#90 reason=ci_red landed=none",
        "abort-pending": "TRAIN aborted: train#0 reason=formation_interrupted landed=none",
    }[case]
    assert done.stdout.splitlines() == [expected]
    assert len(rig.pushes()) == pushes and not rig.lock().exists()


@pytest.mark.parametrize("case", ["close", "abort", "abort-pending"])
def test_a_failed_ls_remote_names_the_reachability_check_and_no_delete(rig, case):
    train, verb, extra = failing_delete_train(rig, case)
    before = train.path.read_bytes()
    (rig.dir / "ls-remote-fail").write_text("1")
    result = run_verb(train, verb, extra)
    ref = f"refs/heads/train/{train.id}"
    line = refused(result, f"train_branch_delete_failed: {ref}: {LS_REMOTE_FAILED}; ")
    command = printed_command(rig, verb, train.id, extra)
    assert line == (f"train_branch_delete_failed: {ref}: {LS_REMOTE_FAILED}; "
                    f"check that {REPOSITORY} is reachable, then run {verb} again: {shlex.join(command)}")
    # A read failure: the branch's state is unknown, so no delete is named.
    assert "git push" not in line and "--delete" not in line
    assert [push for push in rig.pushes() if "--delete" in push] == []
    assert train.path.read_bytes() == before and rig.lock().exists()


def test_a_refused_delete_in_forms_rollback_names_the_hand_delete_then_abort(rig):
    first, second = two_members(rig)
    (rig.dir / "pr-create-fail").write_text("1")
    (rig.dir / "delete-fail").write_text("1")
    result = rig.form(first, second)
    assert result.returncode == 3, (result.returncode, result.stdout, result.stderr)
    train_id, doc = formation_record(rig)
    ref = f"refs/heads/train/{train_id}"
    extra = ["--reason", "train_pr_create_failed"]
    command = printed_command(rig, "abort", train_id, extra)
    # No train is open to `form` again and no abort ran yet: the step is
    # `abort`, never `form` and never `abort again`.
    [line] = [line for line in result.stderr.splitlines() if "train_branch_delete_failed" in line]
    assert line == (f"train-pr: rollback_failed: train_branch_delete_failed: {ref}: {DELETE_REFUSED}; "
                    f"git push {REPOSITORY} --delete {ref} then run abort: {shlex.join(command)}")
    assert "train-pr: refused: train_pr_create_failed: could not add label" in result.stderr
    assert (f"train-pr: rollback_branch_kept: {ref}: the record reads pending, not aborted; not deleted"
            in result.stderr.splitlines())
    assert doc["state"] == "pending" and rig.lock().exists() and rig.train_refs() == [ref]
    # The two lines run as printed.
    (rig.dir / "delete-fail").unlink()
    (rig.dir / "pr-create-fail").unlink()
    delete, rerun = line.split("; ", 1)[1].split(" then run abort: ")
    deleted = subprocess.run(shlex.split(delete), env=rig.env(), cwd=rig.repo, capture_output=True, text=True)
    assert deleted.returncode == 0, deleted.stderr
    words = runnable(rig, rerun)
    assert words == command
    done = subprocess.run(words, env=rig.env(), capture_output=True, text=True)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert done.stdout.splitlines() == ["TRAIN aborted: train#0 reason=train_pr_create_failed landed=none"]
    assert rig.train_refs() == [] and not rig.lock().exists()


def test_refused_delete_after_external_abort_names_the_hand_delete_and_no_verb(rig):
    result, train_id, doc = external_abort_during_push(rig, "delete-fail")
    assert result.returncode == 3, (result.returncode, result.stdout, result.stderr)
    ref = f"refs/heads/train/{train_id}"
    # The record reads aborted and its lock is gone: no verb applies, only the delete.
    [line] = [line for line in result.stderr.splitlines() if "train_branch_delete_failed" in line]
    assert line == (f"train-pr: rollback_failed: train_branch_delete_failed: {ref}: {DELETE_REFUSED}; "
                    f"git push {REPOSITORY} --delete {ref} (the record reads aborted, so no train-pr.sh "
                    "verb deletes this branch)")
    assert "then run" not in line
    assert doc["state"] == "aborted" and not rig.lock().exists() and rig.train_refs() == [ref]


# A refused delete whose `ls-remote` re-read then fails: the branch's state
# is unknown again, so the line names the reachability step and no delete.

@pytest.mark.parametrize("case", ["close", "abort"])
def test_a_refused_delete_whose_re_read_fails_names_the_reachability_check_and_no_delete(rig, case):
    train, verb, extra = failing_delete_train(rig, case)
    before = train.path.read_bytes()
    (rig.dir / "delete-fail").write_text("1")
    (rig.dir / "delete-arms-ls-remote-fail").write_text("1")
    result = run_verb(train, verb, extra)
    ref = f"refs/heads/train/{train.id}"
    # The exit code and prefix of every refused delete; the detail is the re-read's.
    line = refused(result, f"train_branch_delete_failed: {ref}: {LS_REMOTE_FAILED}; ")
    command = printed_command(rig, verb, train.id, extra)
    assert line == (f"train_branch_delete_failed: {ref}: {LS_REMOTE_FAILED}; "
                    f"check that {REPOSITORY} is reachable, then run {verb} again: {shlex.join(command)}")
    assert "git push" not in line and "--delete" not in line
    # The delete ran (and was refused) before the re-read failed.
    assert len([push for push in rig.pushes() if "--delete" in push]) == 1
    assert (rig.dir / "ls-remote-fail").exists()
    assert train.path.read_bytes() == before and rig.lock().exists()
    assert rig.train_refs() == [ref]


def test_refused_delete_after_external_abort_with_failed_reread_names_only_the_read(rig):
    result, train_id, doc = external_abort_during_push(rig, "delete-fail", "delete-arms-ls-remote-fail")
    assert result.returncode == 3, (result.returncode, result.stdout, result.stderr)
    ref = f"refs/heads/train/{train_id}"
    [line] = [line for line in result.stderr.splitlines() if "train_branch_delete_failed" in line]
    assert line == (f"train-pr: rollback_failed: train_branch_delete_failed: {ref}: {LS_REMOTE_FAILED}; "
                    f"check that {REPOSITORY} is reachable, then read the branch: "
                    f"git ls-remote {REPOSITORY} {ref}")
    assert "git push" not in line and "--delete" not in line and "then run" not in line
    assert "train-pr: refused: train_lock_lost: " in result.stderr
    # The delete ran (and was refused) before the re-read failed.
    assert len([push for push in rig.pushes() if "--delete" in push]) == 1
    assert doc["state"] == "aborted" and not rig.lock().exists() and rig.train_refs() == [ref]



def nested_abort(rig, flag: str) -> list:
    """The other session's abort: its exit code and output lines."""
    code, *lines = (rig.dir / (flag + ".out")).read_text().splitlines()
    return [code, *lines]


@pytest.mark.parametrize("flag", ["delete-abort-first", "delete-abort-after"])
def test_abort_excludes_another_abort_across_the_delete(rig, flag):
    train = Formed(rig, list(two_members(rig)))
    (rig.dir / flag).write_text("superseded\n")
    result = train.abort("ci_red")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["TRAIN aborted: train#90 reason=ci_red landed=none"]
    code, line = nested_abort(rig, flag)
    assert code == "2" and "train_manifest_busy:" in line, line
    assert train_log(rig) == f"train-pr: train #90 {train.id} aborted reason=ci_red landed=0/2\n"
    doc = train.doc()
    assert doc["state"] == "aborted" and doc["abort_reason"] == "ci_red"
    assert rig.train_refs() == [] and not rig.lock().exists()


@pytest.mark.parametrize("flag", ["delete-abort-first", "delete-abort-after"])
def test_forms_rollback_racing_an_abort_logs_one_line(rig, flag):
    first, second = two_members(rig)
    (rig.dir / "pr-create-fail").write_text("1")
    (rig.dir / flag).write_text("formation_interrupted\n")
    result = rig.form(first, second)
    refused(result, "train_pr_create_failed: could not add label")
    assert "rollback_failed" not in result.stderr and "rollback_branch_kept" not in result.stderr
    code, line = nested_abort(rig, flag)
    assert code == "2" and "train_manifest_busy:" in line, line
    train_id, doc = formation_record(rig)
    assert train_log(rig) == f"train-pr: train #0 {train_id} aborted reason=train_pr_create_failed landed=0/2\n"
    assert doc["state"] == "aborted" and doc["abort_reason"] == "train_pr_create_failed"
    assert rig.train_refs() == [] and not rig.lock().exists()


WORKER = r'''
import fcntl, os, sys
sys.path.insert(0, sys.argv[1])
import train_pr, review_receipts
stage, route, *args = sys.argv[2:]
flock, replace, append = fcntl.flock, os.replace, train_pr.write_all

def stop(at):
    if at == stage:
        print("paused", flush=True)
        assert sys.stdin.readline() == "resume\n"

def lock(fd, flags):
    if flags == fcntl.LOCK_EX:
        stop("log")
    else:
        stop("before")
    flock(fd, flags)
    if flags & fcntl.LOCK_NB:
        stop("owned")

def rename(src, dst, **kw):
    stop("pre-rename")
    replace(src, dst, **kw)
    stop("post-rename")

def write(fd, data):
    stop("pre-append")
    append(fd, data)
    stop("post-append")

fcntl.flock, os.replace, train_pr.write_all = lock, rename, write
if route.startswith("admission-"):
    import merge_pr_context as context
    original = context.RG.gate.admit
    def admit(argv, **kwargs):
        if argv[1].endswith("/12"):
            # A reviewed-head land can immediately admit the update too.
            context.RG.gate.admit = original
            stop("admission")
            if route == "admission-exception":
                raise OSError("injected read failure")
        return original(argv, **kwargs)
    context.RG.gate.admit = admit
    code = train_pr.main(args)
    stop("released")
    sys.exit(code)
elif route == "release":
    try:
        with train_pr.operation(*args[:2]):
            if args[2] == "error":
                raise ValueError
    except ValueError:
        pass
    stop("released")
else:
    sys.exit((train_pr if route == "coordinator" else review_receipts).main(args))
'''


@contextmanager
def paused(rig, stage, route, *args):
    with subprocess.Popen([sys.executable, "-I", "-c", WORKER, str(rig.scripts), stage, route, *args],
                          env=rig.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as worker:
        try:
            assert select.select([worker.stdout], [], [], 20)[0], stage
            assert worker.stdout.readline() == "paused\n", stage
            yield worker
        finally:
            if worker.poll() is None:
                worker.kill()


def resume(worker):
    out, err = worker.communicate("resume\n", timeout=20)
    assert worker.returncode == 0, (out, err)
    return out


@pytest.mark.parametrize("pending", [False, True])
def test_operation_precedes_log_lock(rig, pending):
    train = Formed(rig, list(two_members(rig)))
    if pending:
        as_pending(train)
    with (rig.scratch / "trains.log").open("ab") as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        with paused(rig, "log", "coordinator", *abort_words(rig, train, "ci_red")) as worker:
            worker.stdin.write("resume\n")
            worker.stdin.flush()
            refused(train.close(), "train_manifest_busy:")
            log.close()
            out, err = worker.communicate(timeout=20)
            assert worker.returncode == 0, (out, err)
    number = 0 if pending else TRAIN_NUMBER
    assert train_log(rig) == f"train-pr: train #{number} {train.id} aborted reason=ci_red landed=0/2\n"
    assert train.doc()["state"] == "aborted" and not rig.lock().exists()
    assert rig.train_refs() == []


def test_f23_manifest_is_private_single_link_and_complete(rig):
    members = three_members(rig)
    main = rig.main()
    match = formed(rig.form(*members))
    assert len(rig.manifests()) == 1
    path = rig.manifests()[0]
    train_id = path.parent.name
    status = os.lstat(path)
    assert stat.S_ISREG(status.st_mode) and stat.S_IMODE(status.st_mode) == 0o600 and status.st_nlink == 1
    lock = os.lstat(rig.lock())
    assert stat.S_IMODE(lock.st_mode) == 0o600 and lock.st_nlink == 1
    assert json.loads(rig.lock().read_text()) == {"id": train_id, "manifest": str(path)}
    manifest = json.loads(path.read_text())
    heads = [sha for _, sha in members]
    files = [["docs/one.md"], ["base.txt", "notes/two.txt"], ["src/three.py"]]
    union = sorted(path for listed in files for path in listed)
    expected_members = []
    for position, ((member_url, head), listed) in enumerate(zip(members, files)):
        base = run_git(rig.repo, "merge-base", head, main)
        patch = run_git(rig.repo, "diff", "--binary", base, head) + "\n"
        patch_id = subprocess.run(["git", "patch-id", "--verbatim"], input=patch, capture_output=True,
                                  text=True, check=True).stdout.split()[0]
        expected_members.append({
            "pr": 11 + position, "url": member_url, "head": head, "files": listed,
            "files_sha256": digest(listed), "patch_id": patch_id,
            "expected_tree": octopus_tree(rig, main, heads[:position + 1]),
            "receipts": str(rig.store),
            "approved_head": head, "items": [f"pr-{11 + position}"],
        })
    assert manifest == {
        "version": 1,
        "id": train_id,
        "repo": SLUG,
        "base": "main",
        "main": main,
        "branch": f"train/{train_id}",
        "head": match["head"],
        "final_tree": match["tree"],
        "union": union,
        "union_sha256": digest(union),
        "expected_workflows": UNFILTERED,
        "receipts": str(rig.store),
        "members": expected_members,
        "state": "formed",
        "pending_at": manifest["pending_at"],
        "formed_at": manifest["formed_at"],
        "train_pr": TRAIN_NUMBER,
        "train_url": TRAIN_URL,
    }
    assert re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}", train_id)
    # Wall-clock reads can step back; no ordering is promised.
    for field in ("pending_at", "formed_at"):
        assert re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", manifest[field])
        datetime.datetime.strptime(manifest[field], STAMP)
    create = rig.pr_creates()
    assert len(create) == 1
    argv = create[0]
    for flag, value in (("--repo", SLUG), ("--base", "main"), ("--head", f"train/{train_id}"),
                        ("--title", "train: #11 #12 #13"), ("--label", "train")):
        assert argv[argv.index(flag) + 1] == value, argv
    assert "--draft" in argv
    assert "This pull request is never merged. It carries one CI run for its members." in argv[
        argv.index("--body") + 1]
    assert match["number"] == str(TRAIN_NUMBER) and match["members"] == "#11,#12,#13"
    assert match["workflows"] == "Commit identity,Ledger leak,Workflow triggers"


def test_f24_expected_workflows_are_the_ones_the_members_paths_select(rig):
    one = rig.member(11, {"launchd-kit/one.sh": "echo one\n"})
    two = rig.member(12, {"roadmaps/two.md": "two\n"})
    match = formed(rig.form((url(11), one), (url(12), two)))
    manifest = json.loads(rig.manifests()[0].read_text())
    # CI selects launchd-kit/; Skills CI selects nothing here; three run always.
    assert manifest["expected_workflows"] == {CI_PATH: "CI", **UNFILTERED}
    assert match["workflows"] == "CI,Commit identity,Ledger leak,Workflow triggers"


def test_form_refuses_a_train_no_workflow_runs_on(rig):
    # Nothing could certify it: no workflow file is left on main.
    run_git(rig.repo, "rm", "-q", "-r", ".github")
    run_git(rig.repo, "commit", "-q", "-m", "no workflows")
    run_git(rig.repo, "push", "-q", "origin", "main")
    first, second = two_members(rig)
    refused(rig.form(first, second), "train_no_expected_workflows: ")
    nothing_left(rig)


# F25-F26.

def test_f25_members_in_one_directory_form_with_a_warning(rig):
    one = rig.member(11, {"skills/_lib/ledger/a.py": "a = 1\n"})
    two = rig.member(12, {"skills/_lib/ledger/b.py": "b = 2\n"})
    result = rig.form((url(11), one), (url(12), two))
    formed(result)
    assert result.stdout.splitlines()[1:] == ["train_related_warning: #11 #12 skills/_lib/ledger/"]


def test_f26_git_without_merge_tree_write_tree_refuses(rig):
    first, second = two_members(rig)
    (rig.dir / "merge-tree-unsupported").write_text("1")
    refused(rig.form(first, second), "train_git_too_old: ")
    nothing_left(rig)


def test_f26_git_older_than_2_38_refuses_before_any_merge(rig):
    first, second = two_members(rig)
    (rig.dir / "git-version-old").write_text("1")
    refused(rig.form(first, second), "train_git_too_old: 2.37")
    nothing_left(rig)


# The command's own grammar.

@pytest.mark.parametrize("argv", [
    ["ready", "--receipts", "RECEIPTS", "--scratch", "SCRATCH"],
    ["ready", "--receipts", "RECEIPTS", "--scratch", "SCRATCH", "20260101T000000Z-abcdef", "extra"],
    ["ready", "--scratch", "SCRATCH", "20260101T000000Z-abcdef"],
])
def test_ready_takes_the_store_the_scratch_and_one_train_id(rig, argv):
    argv = [str(rig.store) if word == "RECEIPTS" else str(rig.scratch) if word == "SCRATCH" else word
            for word in argv]
    result = rig.run(*argv)
    assert result.returncode == 2
    assert "train-pr.sh ready --receipts DIR --scratch DIR <train id>" in result.stderr
    assert rig.calls() == []


@pytest.mark.parametrize("which, reason", [
    ("url", "pr_url_invalid: https://github.com/example/repo/pull/12/files"),
    ("sha", "sha_invalid: "),
])
def test_f1_member_arguments_are_literal(rig, which, reason):
    first, second = two_members(rig)
    if which == "url":
        second = (second[0] + "/files", second[1])
    else:
        second = (second[0], second[1][:12])
    refused(rig.form(first, second), reason)
    nothing_left(rig)


def test_scratch_must_be_the_receipt_store_parent(rig):
    first, second = two_members(rig)
    other = rig.tmp / "elsewhere"
    other.mkdir()
    refused(rig.form(first, second, scratch=other), "train_scratch_not_store_parent: ")
    assert not (other / "trains").exists()
    nothing_left(rig)


# Landing, closing and aborting a formed train.

class Formed:
    """A formed train: its id, manifest path, members, and the main it formed on."""

    def __init__(self, rig, members, flags=()):
        self.rig = rig
        self.main = rig.origin_main()
        self.members = members
        self.match = formed(rig.form(*members, flags=flags))
        [self.path] = rig.manifests()
        self.id = self.path.parent.name
        doc = self.doc()
        # The train pull request, as GitHub serves it to the state read.
        (rig.dir / f"state-{TRAIN_NUMBER}.json").write_text(json.dumps({"data": {"repository": {
            "defaultBranchRef": {"name": "main"},
            "pullRequest": {
                "headRefOid": doc["head"], "headRefName": doc["branch"], "baseRefName": "main",
                "baseRefOid": self.main, "state": "OPEN", "isDraft": False, "body": "train",
                "changedFiles": len(doc["union"]),
            },
        }}}))
        self.mark = len(rig.calls())

    def doc(self) -> dict:
        return json.loads(self.path.read_text())

    def rewrite(self, doc: dict) -> None:
        """Replace the manifest whole, 0600, as merge-pr.sh does."""
        temporary = self.path.with_name(".train.json.test")
        temporary.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
        temporary.chmod(0o600)
        os.replace(temporary, self.path)

    def land(self) -> subprocess.CompletedProcess:
        self.mark = len(self.rig.calls())
        return self.rig.train_command("land", self.id)

    def close(self) -> subprocess.CompletedProcess:
        self.mark = len(self.rig.calls())
        return self.rig.train_command("close", self.id)

    def abort(self, reason: str = "ci_red") -> subprocess.CompletedProcess:
        self.mark = len(self.rig.calls())
        return self.rig.train_command("abort", self.id, "--reason", reason)

    def calls(self) -> list:
        """The gh calls since the last command, each as a short tuple."""
        shown = []
        for call in self.rig.calls()[self.mark:]:
            if call[:2] == ["api", "graphql"]:
                shown.append(("graphql", next(arg for arg in call if arg.startswith("number=")).split("=")[1]))
            elif call[:3] == ["api", "--paginate", "--slurp"]:
                shown.append(("list", call[3]))
            elif call[:1] == ["api"] and len(call) == 2:
                shown.append(("api", call[1]))
            else:
                shown.append(tuple(call[:3]))
        return shown

    def squash(self, position: int, *, tree: str | None = None) -> str:
        """GitHub's squash of member `position` onto main, recorded as merge-pr.sh records it."""
        doc = self.doc()
        member = doc["members"][position - 1]
        tip = self.rig.origin_main()
        if tree is None:
            head = member.get("update_head", member["head"])
            tree = self.rig.origin_git("merge-tree", "--write-tree", tip, head).split()[0]
            assert tree == member["expected_tree"]
        squash = self.rig.origin_git("commit-tree", tree, "-p", tip, "-m", f"squash #{member['pr']}")
        self.rig.origin_git("update-ref", "refs/heads/main", squash)
        member["landed"] = squash
        doc["state"] = "landing"
        self.rewrite(doc)
        return squash

    def merge_line(self, number: int, head: str, *, items: str | None = None) -> str:
        return shlex.join([str(self.rig.scripts / "merge-pr.sh"), url(number), head,
                           "--items", items or f"pr-{number}", "--train", str(self.path)])


def ref_read() -> tuple:
    return ("api", "repos/example/repo/git/ref/heads/main")


def runs_read(sha: str) -> tuple:
    return ("list", f"repos/example/repo/actions/runs?head_sha={sha}&per_page=100")


def compare_read(base: str, head: str) -> tuple:
    return ("api", f"repos/example/repo/compare/{base}...{head}")


# The receipt gate's file list, read when land re-gates a member (R4).
FILES_READ = ("api", "--jq", ".files[] | [.filename, .previous_filename] | tojson")


def admission_reads(number, *, update=False):
    state = ("graphql", str(number))
    # Identity, gate snapshot, native proof (update only), tier, recheck, train paths.
    return [state, state, FILES_READ, *([FILES_READ] if update else []),
            state, FILES_READ, FILES_READ, state, FILES_READ]


def commit_fields(rig, sha: str) -> tuple:
    """(parents, tree) of a commit in the origin."""
    raw = rig.origin_git("cat-file", "commit", sha)
    header = raw.split("\n\n", 1)[0].splitlines()
    return ([line.split()[1] for line in header if line.startswith("parent ")],
            next(line.split()[1] for line in header if line.startswith("tree ")))


# P1-P10: preparing a member.

def test_p1_first_member_containing_main_lands_at_its_reviewed_head(rig):
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    before = train.path.read_bytes()
    result = train.land()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [train.merge_line(11, first[1])]
    assert train.calls() == [ref_read(), ("graphql", "90"), ("graphql", "11"), *admission_reads(11),
                             compare_read(train.main, first[1])]
    # Nothing to record: update_head stays absent, the manifest is untouched.
    assert train.path.read_bytes() == before
    assert "update_head" not in train.doc()["members"][0]


def test_p2_second_member_behind_is_updated_once_and_recorded(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    before = train.doc()
    result = train.land()
    assert result.returncode == 0, (result.stdout, result.stderr)
    doc = train.doc()
    update = doc["members"][1]["update_head"]
    assert result.stdout.splitlines() == [train.merge_line(12, update)]
    reviewed = members[1][1]
    assert train.calls() == [
        ref_read(), runs_read(landed), ("graphql", "90"), ("graphql", "12"), *admission_reads(12),
        compare_read(landed, reviewed), ("pr", "update-branch", "12"), ("graphql", "12"),
        *admission_reads(12, update=True),
        runs_read(update),
    ]
    parents, tree = commit_fields(rig, update)
    assert parents == [reviewed, landed]
    assert tree == doc["members"][1]["expected_tree"] == octopus_tree(rig, train.main, [members[0][1], reviewed])
    # Only update_requested (the tip the update was asked for, and when) and update_head changed.
    assert doc["members"][1]["update_requested"]["tip"] == landed
    assert re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                        doc["members"][1]["update_requested"]["at"])
    recorded = json.loads(json.dumps(doc))
    del recorded["members"][1]["update_head"], recorded["members"][1]["update_requested"]
    assert recorded == before
    status = os.lstat(train.path)
    assert stat.S_IMODE(status.st_mode) == 0o600 and status.st_nlink == 1
    # Run again: the recorded head is checked again, nothing is updated twice.
    again = train.land()
    assert again.stdout.splitlines() == [train.merge_line(12, update)]
    assert train.calls() == [ref_read(), runs_read(landed), ("graphql", "90"), ("graphql", "12"),
                             *admission_reads(12, update=True),
                             runs_read(update)]
    assert train.doc() == doc


def test_p3_update_tree_mismatch_leaves_and_halts_the_train(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    (rig.dir / "update-tree-wrong").write_text("12")
    result = train.land()
    line = refused(result, "train_member_tree_mismatch: #12 ")
    assert result.stdout == ""
    doc = train.doc()
    assert doc["members"][1]["left"] == "tree_mismatch"
    assert "update_head" not in doc["members"][1] and "landed" not in doc["members"][1]
    assert doc["state"] == "halted" and doc["halt_reason"] == "member_left #12"
    assert f"expected={doc['members'][1]['expected_tree']}" in line
    assert "#12 left train" in result.stderr
    assert (f"Next: {rig.scripts / 'train-pr.sh'} abort --receipts {rig.store} --scratch {rig.scratch} "
            f"{train.id} --reason member_left, then form a new train") in result.stderr
    assert ("run", "cancel") not in [call[:2] for call in train.calls()]
    assert rig.origin_main() == landed
    # #13's predicted tree holds #12's change, which never landed: the next
    # land refuses before any read, and #13 gets no update-branch.
    before = train.path.read_bytes()
    refused(train.land(), "train_halted: member_left #12")
    assert train.calls() == []
    assert train.path.read_bytes() == before
    assert "left" not in train.doc()["members"][2] and "update_head" not in train.doc()["members"][2]


def test_p2_third_member_lands_on_the_second_members_landing(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    train.squash(1)
    train.squash(2)
    doc = train.doc()
    # Member 2 landed; the tip is its landing, which member 3 is behind.
    third = members[2][1]
    result = train.land()
    assert result.returncode == 0, result.stderr
    update = train.doc()["members"][2]["update_head"]
    assert result.stdout.splitlines() == [train.merge_line(13, update)]
    assert commit_fields(rig, update) == ([third, doc["members"][1]["landed"]], doc["members"][2]["expected_tree"])


def test_p4_update_with_other_parents_leaves(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    (rig.dir / "update-shape-swap").write_text("12")
    result = train.land()
    line = refused(result, "train_update_shape: #12 ")
    assert f"parents={landed},{members[1][1]} expected={members[1][1]},{landed}" in line
    assert result.stdout == ""
    doc = train.doc()
    assert doc["members"][1]["left"] == "update_shape" and "update_head" not in doc["members"][1]
    assert doc["state"] == "halted" and doc["halt_reason"] == "member_left #12"


def test_after_a_member_leaves_the_only_github_write_is_aborts(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    (rig.dir / "update-shape-swap").write_text("12")
    refused(train.land(), "train_update_shape: #12 ")
    pushes, since = len(rig.pushes()), len(rig.calls())
    # Land again, twice, and try to close: no call reaches GitHub at all.
    for _ in range(2):
        refused(train.land(), "train_halted: member_left #12")
        assert train.calls() == []
    refused(train.close(), "train_halted: member_left #12")
    assert train.calls() == []
    assert len(rig.pushes()) == pushes and rig.lock().exists()
    # Abort closes the train pull request and deletes its branch, and nothing else.
    result = train.abort("member_left")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["TRAIN aborted: train#90 reason=member_left landed=#11"]
    assert train.calls() == [("graphql", "90"), ("pr", "close", TRAIN_URL)]
    assert len(rig.pushes()) == pushes + 1 and "--delete" in rig.pushes()[-1]
    writes = [call[:3] for call in rig.calls()[since:] if call[0] in ("pr", "run")]
    assert writes == [["pr", "close", TRAIN_URL]]
    assert rig.origin_main() == landed and not rig.lock().exists()


@pytest.mark.parametrize("command", ["land", "close", "abort"])
def test_a_member_that_left_in_a_train_that_is_not_halted_is_unreadable(rig, command):
    train = Formed(rig, three_members(rig))
    train.squash(1)
    doc = train.doc()
    doc["members"][1]["left"] = "tree_mismatch"
    train.rewrite(doc)
    before = train.path.read_bytes()
    extra = ("--reason", "member_left") if command == "abort" else ()
    result = rig.train_command(command, train.id, *extra)
    refused(result, f"train_manifest_unreadable: {train.path}: a member left but the state is landing, "
                    "not halted, aborted or closed")
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()


def test_p5_main_moved_refuses_before_any_update(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    # A foreign commit with the same tree: only its object id differs.
    tree = commit_fields(rig, landed)[1]
    foreign = rig.origin_git("commit-tree", tree, "-p", landed, "-m", "foreign")
    rig.origin_git("update-ref", "refs/heads/main", foreign)
    before = train.path.read_bytes()
    refused(train.land(), f"train_main_moved: main is at {foreign}, expected {landed}")
    # #12 reads OPEN, not MERGED: there is no landing to reconcile.
    assert train.calls() == [ref_read(), ("graphql", "12")]
    assert train.path.read_bytes() == before


def test_p6_prefix_run_with_a_failed_job_refuses_before_any_update(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    # The run's own conclusion reads success; one of its jobs failed.
    rig.runs([{"id": 501, "name": "CI", "head_sha": landed, "status": "completed", "conclusion": "success",
               "jobs": [{"name": "lint", "conclusion": "success"},
                        {"name": "test-portable", "conclusion": "failure"}]}])
    before = train.path.read_bytes()
    refused(train.land(), "train_prefix_run_red: member=1 run=501 job=test-portable")
    assert train.calls() == [
        ref_read(), runs_read(landed), ("list", "repos/example/repo/actions/runs/501/jobs?per_page=100"),
    ]
    assert train.path.read_bytes() == before


def test_p7_prefix_run_in_flight_does_not_refuse(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    rig.runs([{"id": 502, "name": "CI", "head_sha": landed, "status": "in_progress", "conclusion": None,
               "jobs": [{"name": "test-portable", "conclusion": None}]}])
    result = train.land()
    assert result.returncode == 0, result.stderr
    update = train.doc()["members"][1]["update_head"]
    assert result.stdout.splitlines() == [train.merge_line(12, update)]
    assert ("list", "repos/example/repo/actions/runs/502/jobs?per_page=100") not in train.calls()


def test_p8_cancels_only_the_unfinished_runs_on_the_update_head(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    train.squash(1)
    reviewed = members[1][1]
    # The member's own READY run on its reviewed head, still running: never touched.
    rig.runs([{"id": 777, "name": "CI", "head_sha": reviewed, "status": "in_progress", "conclusion": None}])
    (rig.dir / "update-runs").write_text("1")
    result = train.land()
    assert result.returncode == 0, result.stderr
    update = train.doc()["members"][1]["update_head"]
    cancels = [call for call in train.calls() if call[:2] == ("run", "cancel")]
    assert cancels == [("run", "cancel", "900"), ("run", "cancel", "901")]
    states = {item["id"]: (item["status"], item["conclusion"]) for item in rig.run_list()}
    assert states == {777: ("in_progress", None), 900: ("completed", "cancelled"),
                      901: ("completed", "cancelled"), 902: ("completed", "success")}
    assert result.stdout.splitlines() == [train.merge_line(12, update)]
    assert f"cancelled run 900 on the update head {update}" in result.stderr


def test_p9_land_follows_the_manifest_order_not_the_numbers(rig):
    second = rig.member(12, {"notes/two.txt": "two\n"})
    first = rig.member(11, {"docs/one.md": "one\n"})
    train = Formed(rig, [(url(12), second), (url(11), first)])
    result = train.land()
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [train.merge_line(12, second)]


def test_p10_halted_train_refuses(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    train.squash(1)
    doc = train.doc()
    doc["state"] = "halted"
    doc["halt_reason"] = "train_landed_tree_mismatch member=1 landed_tree=abc expected=def"
    train.rewrite(doc)
    refused(train.land(), "train_halted: train_landed_tree_mismatch member=1 ")
    assert train.calls() == []


def update_calls(train) -> list:
    return [call for call in train.calls() if call[:2] == ("pr", "update-branch")]


def test_land_calls_update_branch_once_per_tip_while_github_serves_the_reviewed_head(rig):
    """TRAIN-UPDATE-ONCE: a stale read of the reviewed head after the call makes no second call."""
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    reviewed = members[1][1]
    # GitHub takes the call and serves the reviewed head on the next two reads.
    (rig.dir / "update-noop").write_text("1")
    (rig.dir / "update-snapshot").write_text("1")
    before = train.doc()
    first = train.land()
    assert update_calls(train) == [("pr", "update-branch", "12")]
    doc = train.doc()
    request = doc["members"][1]["update_requested"]
    assert request["tip"] == landed
    settles = after_settle(request["at"])
    refused(first, f"train_update_pending: #12 still reads head {reviewed}; run land again after {settles}, "
                   f"or abort")
    # Recorded before the call: the manifest GitHub's call saw already names the tip.
    assert json.loads((rig.dir / "update-snapshot.json").read_text())["members"][1]["update_requested"] == request
    recorded = json.loads(json.dumps(doc))
    del recorded["members"][1]["update_requested"]
    assert recorded == before
    # The second land, inside the settle time, reads the stale head again: no second update-branch.
    refused(train.land(), f"train_update_pending: #12 still reads head {reviewed}; update-branch was already "
                          f"requested at {landed} at {request['at']}; run land again after {settles}, or abort")
    assert train.calls() == [
        ref_read(), runs_read(landed), ("graphql", "90"), ("graphql", "12"), *admission_reads(12),
        compare_read(landed, reviewed),
    ]
    assert train.doc() == doc
    # GitHub serves the update it was asked for: land prepares it with no call of its own.
    (rig.dir / "update-noop").unlink()
    served = subprocess.run([str(rig.bin / "gh"), "pr", "update-branch", "12", "--repo", SLUG], env=rig.env(),
                            capture_output=True, text=True)
    assert served.returncode == 0, served.stderr
    result = train.land()
    assert result.returncode == 0, (result.stdout, result.stderr)
    update = train.doc()["members"][1]["update_head"]
    assert result.stdout.splitlines() == [train.merge_line(12, update)]
    assert update_calls(train) == []
    assert commit_fields(rig, update)[0] == [reviewed, landed]


# The settle time: a request for the same tip blocks a second call for
# TRAIN_UPDATE_SETTLE seconds, then counts as one that never reached GitHub.

SETTLE = 120
STAMP = "%Y-%m-%dT%H:%M:%SZ"
T0 = datetime.datetime(2026, 11, 3, 12, 0, 0, tzinfo=datetime.timezone.utc)

CLOCK_AT = r'''
import datetime, sys
sys.path.insert(0, sys.argv[1])
import train_pr

moment = datetime.datetime.strptime(sys.argv[2], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
train_pr._clock = lambda: moment
sys.exit(train_pr.main(sys.argv[3:]))
'''


def stamp(moment: datetime.datetime) -> str:
    return moment.strftime(STAMP)


def after_settle(at: str) -> str:
    moment = datetime.datetime.strptime(at, STAMP).replace(tzinfo=datetime.timezone.utc)
    return stamp(moment + datetime.timedelta(seconds=SETTLE))


def land_at(train, moment: datetime.datetime) -> subprocess.CompletedProcess:
    """`land` on the scratch copy, with train_pr's clock reading `moment`."""
    rig = train.rig
    harness = rig.tmp / "clock-at.py"
    harness.write_text(CLOCK_AT)
    train.mark = len(rig.calls())
    return subprocess.run(["python3", "-I", str(harness), str(rig.scripts), stamp(moment), "land",
                           "--receipts", str(rig.store), "--scratch", str(rig.scratch), train.id],
                          env=rig.env(), capture_output=True, text=True)


def failed_update(rig) -> tuple:
    """A land at T0 whose update-branch call fails: (train, landed tip, reviewed head, manifest)."""
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    reviewed = members[1][1]
    (rig.dir / "update-fail").write_text("1")
    refused(land_at(train, T0), f"train_update_failed: #12: HTTP 502 transient; the request stays recorded, "
                                f"since it may have reached GitHub; run land again after {stamp(T0 + SETTLE_SPAN)}, "
                                f"or abort")
    assert update_calls(train) == [("pr", "update-branch", "12")]
    doc = train.doc()
    # The failed call keeps the record: it may have reached GitHub.
    assert doc["members"][1]["update_requested"] == {"tip": landed, "at": stamp(T0)}
    assert "update_head" not in doc["members"][1]
    (rig.dir / "update-fail").unlink()
    return train, landed, reviewed, doc


SETTLE_SPAN = datetime.timedelta(seconds=SETTLE)


def test_a_failed_update_call_then_land_inside_the_settle_time_refuses_pending_with_no_second_call(rig):
    train, landed, reviewed, doc = failed_update(rig)
    # One second before the settle time ends: still pending, the way out named, no call.
    result = land_at(train, T0 + SETTLE_SPAN - datetime.timedelta(seconds=1))
    refused(result, f"train_update_pending: #12 still reads head {reviewed}; update-branch was already requested "
                    f"at {landed} at {stamp(T0)}; run land again after {stamp(T0 + SETTLE_SPAN)}, or abort")
    assert update_calls(train) == []
    assert train.doc() == doc


def test_a_failed_update_call_then_land_after_the_settle_time_calls_once_and_proceeds(rig):
    train, landed, reviewed, _ = failed_update(rig)
    later = T0 + SETTLE_SPAN
    result = land_at(train, later)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert update_calls(train) == [("pr", "update-branch", "12")]
    member = train.doc()["members"][1]
    # The request is recorded again with the new call's time.
    assert member["update_requested"] == {"tip": landed, "at": stamp(later)}
    assert result.stdout.splitlines() == [train.merge_line(12, member["update_head"])]
    assert commit_fields(rig, member["update_head"])[0] == [reviewed, landed]


def test_a_request_left_by_a_kill_before_the_call_expires_into_one_call(rig):
    """A record written, then the process killed before update-branch ran: one call after the settle time."""
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    reviewed = members[1][1]
    doc = train.doc()
    doc["members"][1]["update_requested"] = {"tip": landed, "at": stamp(T0)}
    train.rewrite(doc)
    refused(land_at(train, T0 + datetime.timedelta(seconds=30)),
            f"train_update_pending: #12 still reads head {reviewed}; update-branch was already requested at "
            f"{landed} at {stamp(T0)}; run land again after {stamp(T0 + SETTLE_SPAN)}, or abort")
    assert update_calls(train) == []
    result = land_at(train, T0 + SETTLE_SPAN + datetime.timedelta(seconds=5))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert update_calls(train) == [("pr", "update-branch", "12")]


def test_a_successful_call_read_stale_inside_the_settle_time_makes_no_second_call(rig):
    """TRAIN-UPDATE-ONCE at fixed times: the call reached GitHub, the reads lag; no second call."""
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    reviewed = members[1][1]
    (rig.dir / "update-noop").write_text("1")
    refused(land_at(train, T0), f"train_update_pending: #12 still reads head {reviewed}; run land again after "
                                f"{stamp(T0 + SETTLE_SPAN)}, or abort")
    assert update_calls(train) == [("pr", "update-branch", "12")]
    refused(land_at(train, T0 + datetime.timedelta(seconds=10)),
            f"train_update_pending: #12 still reads head {reviewed}; update-branch was already requested at "
            f"{landed} at {stamp(T0)}; run land again after {stamp(T0 + SETTLE_SPAN)}, or abort")
    assert update_calls(train) == []
    # GitHub serves the update: land prepares it with no call of its own.
    (rig.dir / "update-noop").unlink()
    served = subprocess.run([str(rig.bin / "gh"), "pr", "update-branch", "12", "--repo", SLUG], env=rig.env(),
                            capture_output=True, text=True)
    assert served.returncode == 0, served.stderr
    result = land_at(train, T0 + datetime.timedelta(seconds=20))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert update_calls(train) == []
    assert train.doc()["members"][1]["update_requested"] == {"tip": landed, "at": stamp(T0)}


def test_an_update_requested_at_another_tip_does_not_block_the_call_at_this_tip(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    doc = train.doc()
    # A fresh request recorded at another commit (main as formed), not at the tip #12 lands on.
    doc["members"][1]["update_requested"] = {"tip": train.main, "at": stamp(T0)}
    train.rewrite(doc)
    result = land_at(train, T0 + datetime.timedelta(seconds=1))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert update_calls(train) == [("pr", "update-branch", "12")]
    after = train.doc()["members"][1]
    assert after["update_requested"] == {"tip": landed, "at": stamp(T0 + datetime.timedelta(seconds=1))}
    assert result.stdout.splitlines() == [train.merge_line(12, after["update_head"])]


@pytest.mark.parametrize("value", [
    "bare", "missing-at", "missing-tip", "extra-key", "offset-at", "no-zone-at", "lower-z-at", "fraction-at",
    "space-at", "impossible-at", "number-at", "tip-UPPER", "tip-short", "tip-long", "tip-newline", "tip-empty",
    "tip-null", "empty-object", None, 12345, ["list"],
])
def test_update_requested_is_a_tip_and_utc_time_or_absent(rig, value):
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    at = stamp(T0)
    near = {
        "bare": landed,
        "missing-at": {"tip": landed},
        "missing-tip": {"at": at},
        "extra-key": {"tip": landed, "at": at, "by": "land"},
        "offset-at": {"tip": landed, "at": "2026-11-03T12:00:00+00:00"},
        "no-zone-at": {"tip": landed, "at": "2026-11-03T12:00:00"},
        "lower-z-at": {"tip": landed, "at": "2026-11-03t12:00:00z"},
        "fraction-at": {"tip": landed, "at": "2026-11-03T12:00:00.5Z"},
        "space-at": {"tip": landed, "at": "2026-11-03 12:00:00Z"},
        "impossible-at": {"tip": landed, "at": "2026-13-03T12:00:00Z"},
        "number-at": {"tip": landed, "at": 1793707200},
        "tip-UPPER": {"tip": landed.upper(), "at": at},
        "tip-short": {"tip": landed[:39], "at": at},
        "tip-long": {"tip": landed + "0", "at": at},
        "tip-newline": {"tip": landed + "\n", "at": at},
        "tip-empty": {"tip": "", "at": at},
        "tip-null": {"tip": None, "at": at},
        "empty-object": {},
    }.get(value, value) if isinstance(value, str) else value
    doc = train.doc()
    doc["members"][1]["update_requested"] = near
    train.rewrite(doc)
    before = train.path.read_bytes()
    refused(train.land(), f"train_manifest_unreadable: {train.path}: member 2 update_requested")
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()


def set_train_pull(rig, **fields) -> None:
    path = rig.dir / f"state-{TRAIN_NUMBER}.json"
    doc = json.loads(path.read_text())
    pull = doc["data"]["repository"]["pullRequest"]
    for key, value in fields.items():
        if value is KeyError:
            pull.pop(key, None)
        else:
            pull[key] = value
    path.write_text(json.dumps(doc))


def test_land_refuses_while_the_train_pull_request_is_a_draft_with_no_update_branch(rig):
    """TRAIN-LAND-DRAFT-CHECK: land before ready makes no irreversible update."""
    members = three_members(rig)
    train = Formed(rig, members)
    landed = train.squash(1)
    reviewed = members[1][1]
    set_train_pull(rig, isDraft=True)
    before = train.path.read_bytes()
    line = refused(train.land(), "train_pr_draft: #90 is still a draft; run ")
    words = runnable(rig, line.split("; run ", 1)[1].rsplit(" first", 1)[0])
    assert words[1:] == ["ready", "--receipts", str(rig.store), "--scratch", str(rig.scratch), train.id]
    assert train.calls() == [ref_read(), runs_read(landed), ("graphql", "90")]
    assert update_calls(train) == []
    assert rig.origin_git("rev-parse", "refs/heads/pr-12") == reviewed
    assert train.path.read_bytes() == before
    # Once ready, the same land updates the member once.
    set_train_pull(rig, isDraft=False)
    result = train.land()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert update_calls(train) == [("pr", "update-branch", "12")]


@pytest.mark.parametrize("case, reason", [
    ("isDraft absent", "train_pr_unreadable: #90: not a pull request read"),
    ("isDraft null", "train_pr_unreadable: #90 isDraft=None"),
    ("isDraft a string", "train_pr_unreadable: #90 isDraft='false'"),
    ("closed", "train_pr_not_open: #90 state='CLOSED'"),
    ("another branch", "train_branch_not_ours: #90 has head branch 'train/other'"),
    ("read fails", "train_pr_unreadable: #90: "),
])
def test_land_refuses_a_train_pull_request_it_cannot_read_as_ready_before_any_update(rig, case, reason):
    members = three_members(rig)
    train = Formed(rig, members)
    train.squash(1)
    if case == "isDraft absent":
        set_train_pull(rig, isDraft=KeyError)
    elif case == "isDraft null":
        set_train_pull(rig, isDraft=None)
    elif case == "isDraft a string":
        set_train_pull(rig, isDraft="false")
    elif case == "closed":
        set_train_pull(rig, state="CLOSED")
    elif case == "another branch":
        set_train_pull(rig, headRefName="train/other")
    else:
        (rig.dir / f"state-{TRAIN_NUMBER}.json").unlink()
    before = train.path.read_bytes()
    refused(train.land(), reason)
    assert update_calls(train) == []
    assert ("graphql", "12") not in train.calls()
    assert train.path.read_bytes() == before


def runnable(rig, command: str) -> list:
    """TRAIN-R-H4: a printed train-pr.sh command's words; its first is the script beside train_pr.py."""
    words = shlex.split(command)
    script = Path(words[0])
    assert script.is_absolute() and script.is_file() and os.access(script, os.X_OK), words[0]
    assert script == rig.scripts / "train-pr.sh", words[0]
    return words


def test_the_leave_hint_runs_as_printed_from_any_directory(rig):
    """TRAIN-R-H4: leave()'s abort hint starts with the train-pr.sh beside it, never a PATH name."""
    members = three_members(rig)
    train = Formed(rig, members)
    train.squash(1)
    (rig.dir / "update-tree-wrong").write_text("12")
    # A train-pr.sh on PATH is never the one printed.
    decoy = rig.bin / "train-pr.sh"
    decoy.write_text("#!/bin/sh\nexit 99\n")
    decoy.chmod(0o755)
    result = train.land()
    refused(result, "train_member_tree_mismatch: #12 ")
    [hint] = [line for line in result.stderr.splitlines() if "Next: " in line]
    words = runnable(rig, hint.split("Next: ", 1)[1].split(", then form a new train", 1)[0])
    assert Path(words[0]) != decoy
    assert words[1:] == ["abort", "--receipts", str(rig.store), "--scratch", str(rig.scratch), train.id,
                         "--reason", "member_left"]
    elsewhere = rig.tmp / "elsewhere"
    elsewhere.mkdir()
    done = subprocess.run(words, env=rig.env(), cwd=elsewhere, capture_output=True, text=True)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert done.stdout.splitlines() == ["TRAIN aborted: train#90 reason=member_left landed=#11"]


def test_wire1_pr1_printed_command(rig):
    """TRAIN-R-H2: the first word is the merge-pr.sh beside train-pr.sh, by absolute path, not PATH."""
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    # A merge-pr.sh on PATH is never the one printed.
    decoy = rig.bin / "merge-pr.sh"
    decoy.write_text("#!/bin/sh\nexit 99\n")
    decoy.chmod(0o755)
    elsewhere = rig.tmp / "elsewhere"
    elsewhere.mkdir()
    result = subprocess.run(["bash", str(rig.scripts / "train-pr.sh"), "land", "--receipts", str(rig.store),
                             "--scratch", str(rig.scratch), train.id], env=rig.env(), cwd=elsewhere,
                            capture_output=True, text=True)
    assert result.returncode == 0, (result.stdout, result.stderr)
    [line] = result.stdout.splitlines()
    words = shlex.split(line)
    gate = Path(words[0])
    assert gate.is_absolute() and gate.is_file() and os.access(gate, os.X_OK), words[0]
    assert gate == rig.scripts / "merge-pr.sh" and gate != decoy
    assert words[1:] == [url(11), first[1], "--items", "pr-11", "--train", str(train.path)]
    done = subprocess.run(words, env=rig.env(), cwd=elsewhere, text=True, capture_output=True)
    assert done.returncode == 2 and "train_merge_unsupported" in done.stderr and not done.stdout
    manifest = Path(words[words.index("--train") + 1])
    assert manifest.is_absolute() and manifest.is_file() and manifest == train.path


@pytest.mark.parametrize("case", ["not executable", "absent"])
def test_land_refuses_when_the_merge_gate_beside_it_cannot_run(rig, case):
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    gate = rig.scripts / "merge-pr.sh"
    if case == "absent":
        gate.unlink()
    else:
        gate.chmod(0o644)
    before = train.path.read_bytes()
    refused(train.land(), f"train_merge_gate_missing: {gate} is not an executable file")
    assert train.calls() == []
    assert train.path.read_bytes() == before


def test_land_refuses_a_train_with_no_member_left_to_land(rig):
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    train.squash(1)
    train.squash(2)
    refused(train.land(), "train_complete: ")
    assert train.calls() == []


@pytest.mark.parametrize("case, reason", [
    ("id", "train_id_invalid: "),
    ("lock", "train_not_open: "),
    ("manifest", "train_manifest_unreadable: "),
])
def test_land_refuses_a_train_it_cannot_read(rig, case, reason):
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    train_id = train.id
    if case == "id":
        train_id = "../" + train.id
    elif case == "lock":
        rig.lock().write_text(json.dumps({"id": "20260101T000000Z-abcdef"}))
    else:
        os.link(train.path, train.path.with_name("second-link"))
    refused(rig.train_command("land", train_id), reason)
    assert train.calls() == []


def as_pending(train) -> None:
    """The record as a formation that did not finish leaves it."""
    doc = train.doc()
    for field in ("train_pr", "train_url", "formed_at"):
        del doc[field]
    doc["state"] = "pending"
    train.rewrite(doc)


@pytest.mark.parametrize("command", ["land", "close", "ready"])
def test_pending_record_refuses_land_close_and_ready_by_name(rig, command):
    train = Formed(rig, list(two_members(rig)))
    as_pending(train)
    before = train.path.read_bytes()
    train.mark = len(rig.calls())
    line = refused(rig.train_command(command, train.id),
                   f"train_pending: {train.id} formation did not finish; run ")
    words = runnable(rig, line.split("; run ", 1)[1])
    assert words[1:] == ["abort", "--receipts", str(rig.store), "--scratch", str(rig.scratch), train.id,
                         "--reason", "formation_interrupted"]
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()
    # The command runs as printed, from another directory.
    elsewhere = rig.tmp / "elsewhere"
    elsewhere.mkdir()
    done = subprocess.run(words, env=rig.env(), cwd=elsewhere, capture_output=True, text=True)
    assert done.stdout.splitlines() == ["TRAIN aborted: train#0 reason=formation_interrupted landed=none"], done.stderr
    assert not rig.lock().exists()


@pytest.mark.parametrize("case, reason", [
    ("pending with train_pr", "train_pending: "),
    ("aborted before formed without train_pr", "train_halted: state=aborted"),
    ("formed without train_pr", "train_manifest_unreadable: PATH: train_pr"),
    ("aborted after formed without train_pr", "train_manifest_unreadable: PATH: train_pr"),
    ("train_url without train_pr", "train_manifest_unreadable: PATH: train_pr"),
    ("pending with a wrong train_url", "train_manifest_unreadable: PATH: train_url"),
    ("unknown state", "train_manifest_unreadable: PATH: state"),
    ("empty pending_at", "train_manifest_unreadable: PATH: pending_at"),
])
def test_the_record_grammar_and_its_near_misses(rig, case, reason):
    train = Formed(rig, list(two_members(rig)))
    doc = train.doc()
    if case == "pending with train_pr":
        doc["state"] = "pending"
        del doc["formed_at"]
    elif case == "aborted before formed without train_pr":
        doc["state"] = "aborted"
        for field in ("train_pr", "train_url", "formed_at"):
            del doc[field]
    elif case == "formed without train_pr":
        del doc["train_pr"], doc["train_url"]
    elif case == "aborted after formed without train_pr":
        doc["state"] = "aborted"
        del doc["train_pr"], doc["train_url"]
    elif case == "train_url without train_pr":
        del doc["train_pr"]
    elif case == "pending with a wrong train_url":
        doc["state"] = "pending"
        doc["train_url"] = url(TRAIN_NUMBER + 1)
    elif case == "unknown state":
        doc["state"] = "Pending"
    else:
        doc["pending_at"] = ""
    train.rewrite(doc)
    before = train.path.read_bytes()
    refused(train.land(), reason.replace("PATH", str(train.path)))
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()


def interrupted_landing(rig, train, *, tree: str | None = None) -> str:
    """merge-pr.sh's landing of member 1 up to its merge call, then GitHub's squash, unrecorded."""
    member = train.doc()["members"][0]
    landing = subprocess.run(
        ["python3", "-I", str(rig.scripts / "review_receipts.py"), "train-landing", member["head"],
         str(rig.store), str(member["pr"]), "--manifest", str(train.path)],
        env=rig.env(), capture_output=True, text=True,
    )
    assert landing.returncode == 0, (landing.stdout, landing.stderr)
    tip = rig.origin_main()
    if tree is None:
        tree = rig.origin_git("merge-tree", "--write-tree", tip, member["head"]).split()[0]
    squash = rig.origin_git("commit-tree", tree, "-p", tip, "-m", f"squash #{member['pr']}")
    rig.origin_git("update-ref", "refs/heads/main", squash)
    path = rig.dir / f"state-{member['pr']}.json"
    state = json.loads(path.read_text())
    state["data"]["repository"]["pullRequest"]["state"] = "MERGED"
    path.write_text(json.dumps(state))
    return squash


def test_land_records_a_merged_member_whose_landing_was_not_recorded(rig):
    members = three_members(rig)
    train = Formed(rig, members)
    squash = interrupted_landing(rig, train)
    doc = train.doc()
    assert doc["state"] == "landing" and "landed" not in doc["members"][0]
    result = train.land()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout == ""
    assert (f"train-pr: #11's landing was recorded after an interrupted merge: ok landed={squash} "
            f"tree={doc['members'][0]['expected_tree']}; run land again") in result.stderr
    after = train.doc()
    assert after["members"][0]["landed"] == squash and after["state"] == "landing"
    assert train_log(rig) == (f"merge-pr: train #90 member 1/3 {url(11)} head={members[0][1]} landed={squash} "
                              f"tree={doc['members'][0]['expected_tree']}\n")
    again = train.land()
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert again.stdout.splitlines() == [train.merge_line(12, train.doc()["members"][1]["update_head"])]


def test_land_halts_a_merged_member_whose_unrecorded_landing_has_another_tree(rig):
    train = Formed(rig, three_members(rig))
    wrong = rig.origin_git("rev-parse", train.main + "^{tree}")
    interrupted_landing(rig, train, tree=wrong)
    refused(train.land(), "train_halted: train_landed_interrupted member=1 pr=#11: landed_tree=")
    doc = train.doc()
    assert doc["state"] == "halted" and doc["halt_reason"].startswith("train_landed_interrupted member=1 ")
    assert "landed" not in doc["members"][0]


# C1-C6: closing and aborting.

def all_landed(rig) -> Formed:
    train = Formed(rig, three_members(rig))
    for position in (1, 2, 3):
        train.squash(position)
    return train


def test_c1_close_comments_closes_deletes_and_releases(rig):
    train = all_landed(rig)
    doc = train.doc()
    result = train.close()
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"TRAIN closed: train#90 landed=#11,#12,#13 tree={doc['final_tree']}"]
    calls = train.calls()
    assert calls == [ref_read(), ("graphql", "90"), ("pr", "close", TRAIN_URL)]
    close_call = rig.calls()[-1]
    comment = close_call[close_call.index("--comment") + 1]
    for position, member in enumerate(doc["members"], 1):
        assert (f"| {position} | {member['url']} | `{member['head']}` | `{member['head']}` | "
                f"`{member['landed']}` | `{member['expected_tree']}` |") in comment
    assert f"The base branch reached the train's final tree `{doc['final_tree']}`." in comment
    assert rig.train_refs() == [] and "--delete" in rig.pushes()[-1]
    after = train.doc()
    assert after["state"] == "closed" and re.fullmatch(r"[0-9-]+T[0-9:]+Z", after["closed_at"])
    assert after["members"] == doc["members"]
    assert not rig.lock().exists()


def test_c1_final_tree_mismatch_refuses_and_keeps_the_lock(rig):
    train = Formed(rig, three_members(rig))
    train.squash(1)
    train.squash(2)
    # Member 3's landing has a tree other than its predicted one.
    wrong = commit_fields(rig, train.doc()["members"][0]["landed"])[1]
    train.squash(3, tree=wrong)
    before = train.path.read_bytes()
    pushes = len(rig.pushes())
    refused(train.close(), "train_final_tree_mismatch: member=3 ")
    assert rig.lock().exists()
    assert train.path.read_bytes() == before
    assert train.calls() == [ref_read()]
    assert len(rig.pushes()) == pushes and len(rig.train_refs()) == 1


def test_c2_incomplete_train_refuses_and_changes_nothing(rig):
    train = Formed(rig, three_members(rig))
    train.squash(1)
    train.squash(2)
    before = train.path.read_bytes()
    pushes = len(rig.pushes())
    refused(train.close(), "train_incomplete: #13")
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()
    assert len(rig.pushes()) == pushes and len(rig.train_refs()) == 1


def test_c3_a_member_that_left_halts_the_train_close_refuses_and_abort_releases(rig):
    train = Formed(rig, three_members(rig))
    train.squash(1)
    second = train.squash(2)
    (rig.dir / "update-tree-wrong").write_text("13")
    refused(train.land(), "train_member_tree_mismatch: #13 ")
    doc = train.doc()
    assert doc["members"][2]["left"] == "tree_mismatch"
    assert doc["state"] == "halted" and doc["halt_reason"] == "member_left #13"
    # Close refuses a halted train and changes nothing; the lock stays.
    before = train.path.read_bytes()
    pushes = len(rig.pushes())
    refused(train.close(), "train_halted: member_left #13")
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()
    assert len(rig.pushes()) == pushes and len(rig.train_refs()) == 1
    # Abort releases it; the landed members stay landed.
    result = train.abort("member_left")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["TRAIN aborted: train#90 reason=member_left landed=#11,#12"]
    assert train.calls() == [("graphql", "90"), ("pr", "close", TRAIN_URL)]
    after = train.doc()
    assert after["state"] == "aborted" and after["abort_reason"] == "member_left"
    assert after["members"] == doc["members"]
    assert second == rig.origin_main()
    assert rig.train_refs() == [] and not rig.lock().exists()
    assert (rig.scratch / "trains.log").read_text() == (
        f"train-pr: train #90 {train.id} aborted reason=member_left landed=2/3\n")


def test_c4_close_reads_the_last_landing_not_the_moved_tip(rig):
    train = all_landed(rig)
    last = train.doc()["members"][2]["landed"]
    # A later merge changed main's tree.
    run_git(rig.repo, "fetch", "-q", "origin", "main")
    run_git(rig.repo, "checkout", "-q", "-B", "later", "FETCH_HEAD")
    (rig.repo / "later.txt").write_text("later\n")
    run_git(rig.repo, "add", "later.txt")
    run_git(rig.repo, "commit", "-q", "-m", "later")
    run_git(rig.repo, "push", "-q", "origin", "later:main")
    assert rig.origin_main() != last
    result = train.close()
    assert result.returncode == 0, result.stderr
    assert train.doc()["state"] == "closed"


def test_c4_close_refuses_a_landing_that_is_not_on_main(rig):
    train = Formed(rig, three_members(rig))
    train.squash(1)
    train.squash(2)
    landed = train.squash(3)
    # Main was put back behind the last landing.
    rig.origin_git("update-ref", "refs/heads/main", train.doc()["members"][1]["landed"])
    refused(train.close(), f"train_final_not_on_main: member=3 landed={landed} ")
    assert rig.lock().exists() and train.doc()["state"] == "landing"


def test_c5_abort_closes_deletes_logs_and_leaves_landed_members(rig):
    train = Formed(rig, three_members(rig))
    landed = train.squash(1)
    doc = train.doc()
    result = train.abort("ci_red")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["TRAIN aborted: train#90 reason=ci_red landed=#11"]
    assert train.calls() == [("graphql", "90"), ("pr", "close", TRAIN_URL)]
    close_call = rig.calls()[-1]
    assert "Landed members stay landed: #11." in close_call[close_call.index("--comment") + 1]
    assert rig.train_refs() == [] and "--delete" in rig.pushes()[-1]
    after = train.doc()
    assert after["state"] == "aborted" and after["abort_reason"] == "ci_red"
    assert after["members"] == doc["members"] and after["members"][0]["landed"] == landed
    assert rig.origin_main() == landed
    assert (rig.scratch / "trains.log").read_text() == (
        f"train-pr: train #90 {train.id} aborted reason=ci_red landed=1/3\n")
    assert not rig.lock().exists()


def test_c6_abort_twice_refuses_not_open(rig):
    train = Formed(rig, three_members(rig))
    assert train.abort().returncode == 0
    log = (rig.scratch / "trains.log").read_text()
    refused(train.abort(), "train_not_open: ")
    assert train.calls() == []
    assert (rig.scratch / "trains.log").read_text() == log


def test_abort_releases_a_halted_train(rig):
    train = Formed(rig, three_members(rig))
    train.squash(1)
    doc = train.doc()
    doc["state"] = "halted"
    doc["halt_reason"] = "train_log_unwritable: x"
    train.rewrite(doc)
    refused(train.close(), "train_halted: train_log_unwritable: x")
    result = train.abort("halted")
    assert result.returncode == 0, result.stderr
    assert train.doc()["state"] == "aborted" and not rig.lock().exists()


@pytest.mark.parametrize("command", ["close", "abort"])
def test_close_and_abort_delete_only_the_trains_own_branch(rig, command):
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    train.squash(1)
    train.squash(2)
    doc = train.doc()
    doc["branch"] = "main"
    train.rewrite(doc)
    pushes = len(rig.pushes())
    refused(train.close() if command == "close" else train.abort(), "train_branch_not_ours: main ")
    assert train.calls() == []
    assert len(rig.pushes()) == pushes and len(rig.train_refs()) == 1


def test_abort_refuses_a_reason_that_is_not_a_token(rig):
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    refused(train.abort("CI red"), "train_abort_reason_invalid: ")
    assert train.calls() == [] and rig.lock().exists()


@pytest.mark.parametrize("state", ["aborted", "closed"])
def test_c6_a_finished_train_a_member_left_stays_readable_and_releases_the_lock(rig, state):
    train = Formed(rig, three_members(rig))
    train.squash(1)
    (rig.dir / "update-tree-wrong").write_text("12")
    refused(train.land(), "train_member_tree_mismatch: #12 ")
    if state == "aborted":
        assert train.abort("member_left").returncode == 0
    else:
        doc = train.doc()
        doc["state"] = "closed"
        train.rewrite(doc)
    assert train.doc()["members"][1]["left"] == "tree_mismatch"
    # The lock is still there, as when removing it failed: the manifest is read.
    rig.lock().write_text(json.dumps({"id": train.id, "manifest": str(train.path)}))
    before = train.path.read_bytes()
    log = rig.scratch / "trains.log"
    logged = log.read_text() if log.exists() else ""
    result = train.abort("member_left")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [f"TRAIN released: {train.id} ({state})"]
    assert train.calls() == []
    assert train.path.read_bytes() == before
    assert (log.read_text() if log.exists() else "") == logged
    assert not rig.lock().exists()


def test_abort_releases_a_lock_with_no_record(rig):
    train_id = "20260101T000000Z-abcdef"
    rig.trains().mkdir(mode=0o700)
    # A lock naming another train is not this one's to release.
    rig.lock().write_text(json.dumps({"id": "20260101T000000Z-fedcba"}))
    refused(rig.train_command("abort", train_id, "--reason", "stuck"), f"train_not_open: {train_id} ")
    assert rig.lock().exists()
    rig.lock().write_text(json.dumps({"id": train_id, "manifest": str(rig.trains() / train_id / "train.json")}))
    result = rig.train_command("abort", train_id, "--reason", "stuck")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [f"TRAIN released: {train_id} (no record)"]
    assert not rig.lock().exists()
    assert rig.calls() == [] and rig.pushes() == [] and train_log(rig) == ""


def test_abort_releases_a_train_whose_pull_request_was_merged_by_hand(rig):
    train = all_landed(rig)
    path = rig.dir / f"state-{TRAIN_NUMBER}.json"
    state = json.loads(path.read_text())
    state["data"]["repository"]["pullRequest"]["state"] = "MERGED"
    path.write_text(json.dumps(state))
    # close still refuses a merged train pull request, and changes nothing.
    refused(train.close(), f"train_pr_merged: #{TRAIN_NUMBER} ")
    assert rig.lock().exists() and len(rig.train_refs()) == 1 and train.doc()["state"] == "landing"
    result = train.abort("train_pr_merged")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["TRAIN aborted: train#90 reason=train_pr_merged landed=#11,#12,#13"]
    assert train.calls() == [("graphql", str(TRAIN_NUMBER))]
    assert rig.train_refs() == [] and "--delete" in rig.pushes()[-1]
    assert train_log(rig) == (f"train-pr: train #90 {train.id} aborted reason=train_pr_merged landed=3/3 "
                              "train_pr=merged\n")
    assert train.doc()["state"] == "aborted" and not rig.lock().exists()


def test_a_landing_record_refused_for_its_place_halts_with_the_train_landed_prefix(rig):
    train = Formed(rig, three_members(rig))
    head = train.doc()["members"][0]["head"]
    wrong = "f" * 40
    result = subprocess.run(
        ["python3", "-I", str(rig.scripts / "review_receipts.py"), "train-landed", wrong, str(rig.store), "11",
         "--manifest", str(train.path), "--owner", "example", "--repo", "repo"],
        env=rig.env(), capture_output=True, text=True,
    )
    reason = f"train_landed_position member=1 train_manifest_head_mismatch: #11 given={wrong} expected={head}"
    assert result.returncode == 5, (result.stdout, result.stderr)
    assert result.stdout.strip() == reason
    doc = train.doc()
    assert doc["state"] == "halted" and doc["halt_reason"] == reason


# R1-R8: certifying the train (`ready`, through roll-land.sh --train).

def ci_members(rig) -> list:
    """Two members whose paths select CI and the three unfiltered workflows."""
    return [
        (url(11), rig.member(11, {"launchd-kit/one.sh": "echo one\n"})),
        (url(12), rig.member(12, {"roadmaps/two.md": "two\n"})),
    ]


EXPECTED = sorted({CI_PATH: "CI", **UNFILTERED}.items())


# The trigger scope of every make_run run unless a test changes it: a
# first-attempt pull_request run of a head branch in this repository (a test
# that needs the train's own branch sets it).
RUN_SCOPE = {"event": "pull_request", "head_branch": "train/fixture", "head_repository": {"full_name": SLUG},
             "repository": {"full_name": SLUG}, "run_attempt": 1}


def make_run(run_id: int, head: str, path: str, name: str, created: str = AFTER_READY, *,
             status: str = "completed", conclusion: str | None = "success", jobs: list | None = None) -> dict:
    if jobs is None:
        jobs = [{"name": "test suite", "conclusion": "success" if status == "completed" else None}]
    return {"id": run_id, "name": name, "path": path, "head_sha": head, "created_at": created,
            "status": status, "conclusion": conclusion, "jobs": jobs, **RUN_SCOPE}


class ReadyTrain(Formed):
    """A formed train whose pull request is a draft, as `form` opens it."""

    def __init__(self, rig, members=None):
        super().__init__(rig, members or ci_members(rig))
        self.set_pull(isDraft=True)
        doc = self.doc()
        self.head, self.tree = doc["head"], doc["final_tree"]

    def set_pull(self, **fields) -> None:
        path = self.rig.dir / f"state-{TRAIN_NUMBER}.json"
        doc = json.loads(path.read_text())
        doc["data"]["repository"]["pullRequest"].update(fields)
        path.write_text(json.dumps(doc))

    def pull(self) -> dict:
        return json.loads((self.rig.dir / f"state-{TRAIN_NUMBER}.json").read_text())["data"]["repository"][
            "pullRequest"]

    def ready(self) -> subprocess.CompletedProcess:
        self.mark = len(self.rig.calls())
        return self.rig.train_command("ready", self.id)

    def green(self, head: str | None = None, created: str = AFTER_READY) -> list:
        """One completed run per expected workflow on `head`, every job green: runs 701-704."""
        return [make_run(701 + index, head or self.head, path, name, created)
                for index, (path, name) in enumerate(EXPECTED)]

    def asks(self, head: str | None = None) -> list:
        return [f"TRAIN-ASK: {SLUG} train#{TRAIN_NUMBER} head={head or self.head} tree={self.tree} "
                f"run={701 + index} ({name})" for index, (_, name) in enumerate(EXPECTED)]

    def flips(self) -> list:
        return [call for call in self.calls() if call[:2] == ("pr", "ready")]

    def baseline(self):
        return self.rig.trains() / self.id / "ready-baseline.json"

    def marker(self) -> str:
        """A commit on the train head with the final tree, pushed to the train branch, not yet served."""
        marker = self.rig.origin_git("commit-tree", self.tree, "-p", self.head, "-m", "marker")
        self.rig.origin_git("update-ref", "refs/heads/" + self.doc()["branch"], marker)
        return marker

    def move_head(self, tree: str) -> str:
        """A commit on the train head with `tree`, pushed to the train branch and served as its head."""
        moved = self.rig.origin_git("commit-tree", tree, "-p", self.head, "-m", "moved")
        self.rig.origin_git("update-ref", "refs/heads/" + self.doc()["branch"], moved)
        self.set_pull(headRefOid=moved)
        return moved


def roll_land_next(rig, result) -> list:
    """The words of each `roll-land: next: <command>` line; each first word is the train-pr.sh beside it."""
    prefix = "roll-land: next: "
    commands = [line[len(prefix):] for line in result.stderr.splitlines() if line.startswith(prefix)]
    assert commands, result.stderr
    return [runnable(rig, command) for command in commands]


def ready_words(rig, train) -> list:
    """`ready` with the runner's store, <scratch>/receipts, as roll-land.sh --train prints it."""
    return ["ready", "--receipts", str(rig.scratch / "receipts"), "--scratch", str(rig.scratch), train.id]


def abort_words(rig, train, reason: str) -> list:
    return ["abort", "--receipts", str(rig.scratch / "receipts"), "--scratch", str(rig.scratch), train.id,
            "--reason", reason]


def roll_land_refused(result, reason: str) -> str:
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    lines = [line for line in result.stderr.splitlines() if line.startswith("refuse: ")]
    assert lines and lines[0].startswith("refuse: " + reason), result.stderr
    return lines[0]


def test_r1_ready_flips_the_draft_and_certifies_every_expected_workflow(rig):
    train = ReadyTrain(rig)
    # The draft's own run, created before READY, failed: it never counts.
    early = make_run(700, train.head, CI_PATH, "CI", "2026-11-02T11:59:00Z", conclusion="failure",
                     jobs=[{"name": "test suite", "conclusion": "failure"}])
    rig.runs(train.green() + [early])
    before = train.path.read_bytes()
    result = train.ready()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == train.asks()
    assert train.flips() == [("pr", "ready", str(TRAIN_NUMBER))]
    assert train.pull()["isDraft"] is False
    assert json.loads(train.baseline().read_text()) == {"ready_head": train.head}
    assert stat.S_IMODE(os.lstat(train.baseline()).st_mode) == 0o600
    assert "not counted: run 700 " in result.stderr
    # roll-land never writes the manifest.
    assert train.path.read_bytes() == before


def test_r2_a_run_in_progress_is_pending_and_the_train_stays_ready(rig):
    train = ReadyTrain(rig)
    runs = train.green()
    runs[0] = make_run(701, train.head, CI_PATH, "CI", status="in_progress", conclusion=None)
    rig.runs(runs)
    result = train.ready()
    assert result.returncode == 75, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [
        f"train_ci_pending: train#{TRAIN_NUMBER} head={train.head} not finished: CI (run 701)"]
    assert train.pull()["isDraft"] is False and len(train.flips()) == 1
    assert f"scripts/wait-pr --repo {SLUG} --pr {TRAIN_NUMBER} --ci" in result.stderr
    assert f"gh pr ready {TRAIN_NUMBER} --repo {SLUG} --undo, then run ready again" in result.stderr
    assert [words[1:] for words in roll_land_next(rig, result)] == [ready_words(rig, train)]


def test_r3_a_failed_job_in_a_run_that_reads_success_is_red(rig):
    train = ReadyTrain(rig)
    runs = train.green()
    # The run's own conclusion reads success; one of its jobs failed.
    runs[0]["jobs"] = [{"name": "lint", "conclusion": "success"}, {"name": "test suite", "conclusion": "failure"}]
    rig.runs(runs)
    result = train.ready()
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [f"TRAIN-RED: train#{TRAIN_NUMBER} run=701 jobs=test suite"]
    assert f"gh run rerun <run> --failed --repo {SLUG}" in result.stderr
    assert [words[1:] for words in roll_land_next(rig, result)] == [
        ready_words(rig, train), abort_words(rig, train, "ci_red")]


def test_r4_a_skipped_required_job_is_red(rig):
    train = ReadyTrain(rig)
    runs = train.green()
    runs[0]["jobs"] = [{"name": "lint", "conclusion": "success"}, {"name": "test suite", "conclusion": "skipped"}]
    rig.runs(runs)
    result = train.ready()
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [f"TRAIN-RED: train#{TRAIN_NUMBER} run=701 jobs=test suite"]


def test_r5_an_expected_workflow_with_no_run_is_pending_by_name(rig):
    train = ReadyTrain(rig)
    # The three unfiltered workflows ran; CI did not.
    rig.runs(train.green()[1:])
    result = train.ready()
    assert result.returncode == 75, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [
        f"train_ci_pending: train#{TRAIN_NUMBER} head={train.head} no run created after READY {READY_AT} for CI"]


def test_r6_a_head_with_another_tree_refuses_before_the_flip(rig):
    train = ReadyTrain(rig)
    moved = train.move_head(rig.origin_git("rev-parse", train.main + "^{tree}"))
    rig.runs(train.green(head=moved))
    result = train.ready()
    roll_land_refused(result, f"train_head_tree_mismatch: #{TRAIN_NUMBER} head={moved} ")
    assert result.stdout == ""
    assert train.flips() == [] and train.pull()["isDraft"] is True
    assert not train.baseline().exists()


def test_r7_a_marker_commit_with_the_same_tree_certifies(rig):
    train = ReadyTrain(rig)
    marker = train.move_head(train.tree)
    assert marker != train.head
    rig.runs(train.green(head=marker))
    result = train.ready()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == train.asks(head=marker)


def test_ready_refuses_a_head_that_changed_across_the_flip(rig):
    train = ReadyTrain(rig)
    marker = train.marker()
    (rig.dir / "ready-moves-head").write_text(marker)
    rig.runs(train.green())
    result = train.ready()
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert result.stdout == ""
    assert (f"roll-land: train PR head changed across the READY flip (was {train.head}, now {marker}); "
            "nothing is certified") in result.stderr.splitlines()
    assert len(train.flips()) == 1 and not train.baseline().exists()


def test_ready_refuses_a_train_that_still_reads_draft_after_the_flip(rig):
    train = ReadyTrain(rig)
    (rig.dir / "ready-stays-draft").write_text("1")
    rig.runs(train.green())
    result = train.ready()
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert result.stdout == ""
    assert f"roll-land: train PR #{TRAIN_NUMBER} still reads draft after gh pr ready" in result.stderr.splitlines()
    assert len(train.flips()) == 1 and train.pull()["isDraft"] is True and not train.baseline().exists()


def test_certify_refuses_a_head_that_moved_during_certification(rig):
    train = ReadyTrain(rig)
    marker = train.marker()
    # Every run on the flipped head is green; the head moves while they are read.
    (rig.dir / "runs-move-head").write_text(marker)
    rig.runs(train.green())
    result = train.ready()
    roll_land_refused(result, f"train_head_changed: #{TRAIN_NUMBER} is at {marker}, not {train.head}, "
                              "the head certified")
    assert result.stdout == ""
    assert train.pull()["headRefOid"] == marker and len(train.flips()) == 1


def test_a_run_whose_jobs_pass_and_whose_conclusion_does_not_is_red(rig):
    train = ReadyTrain(rig)
    runs = train.green()
    # Every job succeeded; the run itself concluded failure, which merge-pr.sh's L5 refuses.
    runs[0]["conclusion"] = "failure"
    rig.runs(runs)
    result = train.ready()
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [f"TRAIN-RED: train#{TRAIN_NUMBER} run=701 jobs=(run conclusion failure)"]


def test_r8_runs_created_in_the_ready_second_do_not_count(rig):
    train = ReadyTrain(rig)
    rig.runs(train.green(created=READY_AT))
    result = train.ready()
    assert result.returncode == 75, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [
        f"train_ci_pending: train#{TRAIN_NUMBER} head={train.head} no run created after READY {READY_AT} "
        "for CI, Commit identity, Ledger leak, Workflow triggers"]
    assert f"not counted: run 701, 702, 703, 704 on {train.head}" in result.stderr


def test_a_rerun_red_train_run_certifies_at_its_latest_attempt_without_a_second_flip(rig):
    train = ReadyTrain(rig)
    runs = train.green()
    runs[0].update(conclusion="failure", jobs=[{"name": "test suite", "conclusion": "failure"}])
    rig.runs(runs)
    first = train.ready()
    assert first.returncode == 7 and first.stdout.splitlines() == [
        f"TRAIN-RED: train#{TRAIN_NUMBER} run=701 jobs=test suite"]
    # gh run rerun --failed: the same run, its creation time unchanged, green at attempt 2.
    runs[0].update(conclusion="success", run_attempt=2, jobs=[{"name": "test suite", "conclusion": "success"}])
    rig.runs(runs)
    second = train.ready()
    assert second.returncode == 0, (second.stdout, second.stderr)
    assert second.stdout.splitlines() == train.asks()
    assert train.flips() == []
    assert "is already ready: no flip" in second.stderr


def test_ready_refuses_workflows_other_than_the_manifests_and_says_what_next(rig):
    train = ReadyTrain(rig)
    doc = train.doc()
    doc["expected_workflows"] = dict(UNFILTERED)
    train.rewrite(doc)
    rig.runs(train.green())
    result = train.ready()
    roll_land_refused(result, "train_expected_workflows_mismatch: ")
    assert result.stdout == ""
    # The flip happened: the train stays ready, and the reflip is printed.
    assert train.pull()["isDraft"] is False and len(train.flips()) == 1
    assert f"gh pr ready {TRAIN_NUMBER} --repo {SLUG} --undo, then run ready again" in result.stderr
    assert [words[1:] for words in roll_land_next(rig, result)] == [ready_words(rig, train)]


def test_ready_refuses_a_halted_train_before_any_read(rig):
    train = ReadyTrain(rig)
    doc = train.doc()
    doc["state"] = "halted"
    doc["halt_reason"] = "member_left #12"
    train.rewrite(doc)
    refused(train.ready(), "train_halted: member_left #12")
    assert train.calls() == []


@pytest.mark.parametrize("extra", [
    ["--wt", "/tmp"], ["--dry-run"], ["--open"], ["--ci-wait-min", "5"], ["--allow-merge-state", "BLOCKED"],
    ["--title", "x"], ["row-1"],
    ["--decision-return", "/tmp/return.md"],
])
def test_roll_land_train_takes_only_scratch_and_repo(rig, extra):
    train = ReadyTrain(rig)
    result = rig.roll_land("--scratch", str(rig.scratch), "--repo", SLUG, "--train", train.id, *extra)
    roll_land_refused(result, "roll_land_train_usage: --train <train id> takes only --scratch and --repo")
    assert train.calls() == []


def test_the_roll_land_pending_hint_names_the_runners_store_and_runs_as_printed(rig):
    """roll-land.sh --train takes no --receipts: its hint names <scratch>/receipts."""
    train = ReadyTrain(rig)
    as_pending(train)
    before = train.path.read_bytes()
    train.mark = len(rig.calls())
    result = rig.roll_land("--scratch", str(rig.scratch), "--repo", SLUG, "--train", train.id)
    line = roll_land_refused(result, f"train_pending: {train.id} formation did not finish; run ")
    words = runnable(rig, line.split("; run ", 1)[1])
    assert words[1:] == ["abort", "--receipts", str(rig.scratch / "receipts"), "--scratch", str(rig.scratch),
                         train.id, "--reason", "formation_interrupted"]
    assert train.calls() == [] and train.path.read_bytes() == before and rig.lock().exists()
    elsewhere = rig.tmp / "elsewhere"
    elsewhere.mkdir()
    done = subprocess.run(words, env=rig.env(), cwd=elsewhere, capture_output=True, text=True)
    assert done.stdout.splitlines() == ["TRAIN aborted: train#0 reason=formation_interrupted landed=none"], done.stderr
    assert not rig.lock().exists()


@pytest.mark.parametrize("argv, reason", [
    (["--repo", "other/repo", "--train", "ID"], "refuse: train_repo_mismatch: --repo other/repo; "),
    (["--repo", SLUG, "--train", "../ID"], "refuse: train_id_invalid: "),
    (["--repo", SLUG, "--train"], "roll-land: --train needs a train id"),
])
def test_roll_land_train_refuses_another_repository_and_a_malformed_id(rig, argv, reason):
    train = ReadyTrain(rig)
    argv = [word.replace("ID", train.id) for word in argv]
    result = rig.roll_land("--scratch", str(rig.scratch), *argv)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stderr.splitlines()[0].startswith(reason), result.stderr
    assert train.calls() == [] and train.pull()["isDraft"] is True


# Each refusal names the next step.

FORM_AGAIN = "; next: drop #12 from the members (it takes the per-PR path) or fix it, then run form again"


def test_a_member_refused_at_form_names_form_again_and_never_abort(rig):
    """At form no train exists yet, so the way out is to drop or fix the member and form again."""
    first, second = two_members(rig)
    rig.publish(12, second[1], draft=True)
    result = rig.form(first, second)
    line = refused(result, "train_member_refused: #12 pr_is_draft")
    assert line == "train_member_refused: #12 pr_is_draft" + FORM_AGAIN
    assert "abort" not in result.stderr
    nothing_left(rig)


def test_a_member_refused_at_forms_receipt_gate_names_form_again(rig):
    """A refusal from the receipt gate itself carries the same next step."""
    one = rig.member(11, {"docs/one.md": "one\n"})
    head = rig.branch(12, {"notes/two.txt": "two\n"})
    rig.receipt(12, head, rig.publish(12, head), "claude-empirical")
    line = refused(rig.form((url(11), one), (url(12), head)), "train_member_refused: #12 receipts_insufficient")
    assert line.endswith(FORM_AGAIN) and line.count("; next: ") == 1
    assert "abort" not in line
    nothing_left(rig)


def test_a_member_refused_at_land_names_abort_as_a_command_that_runs_as_printed(rig):
    """The train is open at land, so abort is the way out, by the train-pr.sh beside train_pr.py."""
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    rig.publish(11, first[1], draft=True)
    decoy = rig.bin / "train-pr.sh"
    decoy.write_text("#!/bin/sh\nexit 99\n")
    decoy.chmod(0o755)
    before = train.path.read_bytes()
    result = train.land()
    command = shlex.join([str(rig.scripts / "train-pr.sh"), "abort", "--receipts", str(rig.store),
                          "--scratch", str(rig.scratch), train.id, "--reason", "member_refused"])
    line = refused(result, "train_member_refused: #11 ")
    assert line == ("train_member_refused: #11 pr_is_draft; next: fix #11 and run land again, or abort the train: "
                    + command)
    assert not any(call[:2] == ("pr", "update-branch") for call in train.calls())
    assert train.path.read_bytes() == before and rig.lock().exists()
    words = runnable(rig, line.split("or abort the train: ", 1)[1])
    assert Path(words[0]) != decoy
    elsewhere = rig.tmp / "elsewhere"
    elsewhere.mkdir()
    done = subprocess.run(words, env=rig.env(), cwd=elsewhere, capture_output=True, text=True)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert done.stdout.splitlines() == [f"TRAIN aborted: train#{TRAIN_NUMBER} reason=member_refused landed=none"]
    assert not rig.lock().exists()


@pytest.mark.parametrize("command", ["land", "close", "ready"])
def test_a_closed_train_refuses_not_open_and_names_the_release(rig, command):
    """A record that reads closed is a finished train whose lock is still held: not open, not halted."""
    train = Formed(rig, list(two_members(rig)))
    doc = train.doc()
    doc["state"] = "closed"
    train.rewrite(doc)
    before = train.path.read_bytes()
    train.mark = len(rig.calls())
    release = shlex.join([str(rig.scripts / "train-pr.sh"), "abort", "--receipts", str(rig.store),
                          "--scratch", str(rig.scratch), train.id, "--reason", "release"])
    line = refused(rig.train_command(command, train.id), "train_not_open: ")
    assert line == (f"train_not_open: {train.id} is closed (the train finished); its lock is still held: "
                    f"run {release} to release it")
    assert train.calls() == [] and train.path.read_bytes() == before and rig.lock().exists()
    words = runnable(rig, line.split("still held: run ", 1)[1].rsplit(" to release it", 1)[0])
    elsewhere = rig.tmp / "elsewhere"
    elsewhere.mkdir()
    done = subprocess.run(words, env=rig.env(), cwd=elsewhere, capture_output=True, text=True)
    assert done.stdout.splitlines() == [f"TRAIN released: {train.id} (closed)"], done.stderr
    assert not rig.lock().exists()


@pytest.mark.parametrize("command", ["land", "close", "ready"])
@pytest.mark.parametrize("state, reason", [
    ("halted", "train_halted: member_left #12"),
    ("aborted", "train_halted: state=aborted"),
])
def test_a_halted_or_aborted_train_keeps_train_halted(rig, command, state, reason):
    train = Formed(rig, list(two_members(rig)))
    doc = train.doc()
    doc["state"] = state
    if state == "halted":
        doc["halt_reason"] = "member_left #12"
    train.rewrite(doc)
    train.mark = len(rig.calls())
    assert refused(rig.train_command(command, train.id), reason) == reason
    assert train.calls() == [] and rig.lock().exists()


def test_roll_land_train_refuses_a_closed_train_not_open_with_the_runners_store(rig):
    train = ReadyTrain(rig)
    doc = train.doc()
    doc["state"] = "closed"
    train.rewrite(doc)
    train.mark = len(rig.calls())
    result = rig.roll_land("--scratch", str(rig.scratch), "--repo", SLUG, "--train", train.id)
    line = roll_land_refused(result, f"train_not_open: {train.id} is closed (the train finished); ")
    words = runnable(rig, line.split("still held: run ", 1)[1].rsplit(" to release it", 1)[0])
    assert words[1:] == abort_words(rig, train, "release")
    assert train.calls() == [] and train.pull()["isDraft"] is True


def test_a_ready_train_with_no_ready_event_yet_is_pending_and_says_run_ready_again(rig):
    """GitHub's timeline can lag the READY flip: no ready_for_review event yet is exit 75, not a refusal."""
    train = ReadyTrain(rig)
    # Already ready, and the timeline lists no ready_for_review event yet.
    train.set_pull(isDraft=False)
    rig.runs(train.green())
    for result in (train.ready(), rig.roll_land("--scratch", str(rig.scratch), "--repo", SLUG, "--train", train.id)):
        assert result.returncode == 75, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == ""
        lines = result.stderr.splitlines()
        assert (f"pending: train_ready_event_missing: #{TRAIN_NUMBER} has no ready_for_review event; "
                "GitHub's timeline can lag the READY flip: run ready again") in lines
        assert not any(line.startswith(("refuse: ", "train-pr: refused: ")) for line in lines), lines
        assert [words[1:] for words in roll_land_next(rig, result)] == [ready_words(rig, train)]
    assert train.flips() == []


def test_a_ready_event_older_than_a_convert_to_draft_still_refuses_stale(rig):
    train = ReadyTrain(rig)
    train.set_pull(isDraft=False)
    (rig.dir / f"timeline-{TRAIN_NUMBER}.json").write_text(json.dumps([
        {"event": "ready_for_review", "created_at": READY_AT},
        {"event": "convert_to_draft", "created_at": "2026-11-02T12:05:00Z"},
    ]))
    rig.runs(train.green())
    result = train.ready()
    roll_land_refused(result, f"train_ready_event_stale: #{TRAIN_NUMBER} was converted to draft at "
                              "2026-11-02T12:05:00Z, not before its newest ready_for_review at " + READY_AT)
    assert result.stdout == ""


def test_roll_land_train_hints_start_with_the_train_pr_sh_beside_it_and_run_as_printed(rig):
    """Every train-pr.sh command roll-land.sh --train prints is absolute, never PATH, even from a relative scratch."""
    train = ReadyTrain(rig)
    runs = train.green()
    runs[0].update(conclusion="failure", jobs=[{"name": "test suite", "conclusion": "failure"}])
    rig.runs(runs)
    decoy = rig.bin / "train-pr.sh"
    decoy.write_text("#!/bin/sh\nexit 99\n")
    decoy.chmod(0o755)
    result = subprocess.run(["bash", str(rig.scripts / "roll-land.sh"), "--scratch", "scratch", "--repo", SLUG,
                             "--train", train.id], env=rig.env(), cwd=rig.tmp, capture_output=True, text=True)
    assert result.returncode == 7, (result.stdout, result.stderr)
    ready, abort = roll_land_next(rig, result)
    assert ready[1:] == ready_words(rig, train)
    assert abort[1:] == abort_words(rig, train, "ci_red")
    assert Path(ready[0]) != decoy and Path(abort[0]) != decoy
    elsewhere = rig.tmp / "elsewhere"
    elsewhere.mkdir()
    done = subprocess.run(abort, env=rig.env(), cwd=elsewhere, capture_output=True, text=True)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert done.stdout.splitlines() == [f"TRAIN aborted: train#{TRAIN_NUMBER} reason=ci_red landed=none"]


# TRAIN-MULTI-STORE: members whose reviews live in different seats' receipt stores.

MEMBER_RECEIPTS = "--member-receipts"
FORM_USAGE = "train-pr.sh form --receipts DIR --scratch DIR [--member-receipts <PR URL>=<DIR>]..."
STORE_NEXT = "; next: drop #12 from the members (it takes the per-PR path) or fix its store, then run form again"


def named(number: int, store) -> tuple:
    return (MEMBER_RECEIPTS, f"{url(number)}={store}")


def head_message(rig, sha: str) -> list:
    """The message lines of commit `sha` in the origin."""
    return rig.origin_git("cat-file", "commit", sha).split("\n\n", 1)[1].splitlines()


def two_stores(rig) -> tuple:
    """#11 reviewed in the home store, #12 in another seat's store B: (members, B)."""
    other = rig.new_store("seat-b")
    one = rig.member(11, {"docs/one.md": "one\n"})
    two = rig.member(12, {"notes/two.txt": "two\n"}, store=other)
    return [(url(11), one), (url(12), two)], other


def test_t1_a_two_store_train_records_each_store_but_prints_neither(rig):
    members, other = two_stores(rig)
    train = Formed(rig, members, flags=named(12, other))
    doc = train.doc()
    assert doc["receipts"] == str(rig.store)
    assert [member["receipts"] for member in doc["members"]] == [str(rig.store), str(other)]
    # The pushed train head binds each member to its store, by digest, and its recorded
    # approval, in member order, and the home store by digest.
    assert head_message(rig, doc["head"])[-2:] == [
        f"Train-Stores: #11={store_digest(rig.store)}:{members[0][1]} #12={store_digest(other)}:{members[1][1]}",
        f"Train-Home-Store: {store_digest(rig.store)}",
    ]
    assert str(other) not in "\n".join(head_message(rig, doc["head"]))
    first = train.land()
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert first.stdout.splitlines() == [train.merge_line(11, members[0][1])]
    train.squash(1)
    second = train.land()
    assert second.returncode == 0, (second.stdout, second.stderr)
    update = train.doc()["members"][1]["update_head"]
    assert second.stdout.splitlines() == [train.merge_line(12, update)]
    # Nothing is written beside the other seat's store.
    assert sorted(path.name for path in other.parent.iterdir()) == ["receipts"]


def test_t2_a_member_store_the_store_check_refuses_refuses_formation_by_name(rig):
    other = rig.tmp / "seat-b" / "receipts"
    other.mkdir(parents=True)
    os.chmod(other, 0o755)
    one = rig.member(11, {"docs/one.md": "one\n"})
    two = rig.member(12, {"notes/two.txt": "two\n"})
    # No index: merge-pr.sh refuses this store before anything else.
    line = refused(rig.form((url(11), one), (url(12), two), flags=named(12, other)),
                   "train_member_store_refused: #12 receipt_index_missing: ")
    assert line.endswith(STORE_NEXT)
    assert rig.calls() == []
    nothing_left(rig)
    assert not rig.trains().exists()


def test_wire1_pr1_ledger_approval_needs_no_filesystem_receipts(rig):
    other = rig.new_store("seat-b")
    one = rig.member(11, {"docs/one.md": "one\n"})
    # The validated store contains only an empty index.
    two = rig.member(12, {"notes/two.txt": "two\n"})
    formed(rig.form((url(11), one), (url(12), two), flags=named(12, other)))
    assert recorded_members(rig)[1]["receipts"] == str(other)


def test_t4_a_manifest_pointing_a_member_at_a_store_without_its_approval_refuses_at_land(rig):
    members, other = two_stores(rig)
    third = rig.new_store("seat-c")
    train = Formed(rig, members, flags=named(12, other))
    train.squash(1)
    doc = train.doc()
    doc["members"][1]["receipts"] = str(third)
    train.rewrite(doc)
    before = train.path.read_bytes()
    refused(train.land(), "train_manifest_store_unbound: #12 ")
    assert update_calls(train) == []
    assert rig.origin_git("rev-parse", "refs/heads/pr-12") == members[1][1]
    assert train.path.read_bytes() == before


def bare_train_head(rig, doc: dict) -> str:
    """The train head rewritten with the final tree and no Train-Stores or Train-Home-Store trailer."""
    bare = rig.origin_git("commit-tree", doc["final_tree"], "-p", doc["main"], "-m", "train: #11 #12")
    rig.origin_git("update-ref", "refs/keep/bare", bare)
    set_train_pull(rig, headRefOid=bare)
    return bare


def test_t8_a_record_without_stores_is_unreadable_at_land(rig):
    # Land never reads a record without `receipts` as a train formed before
    # the stores, even on a train head that carries no store trailer: the
    # author can rewrite both, so land refuses before any GitHub call.
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    doc = train.doc()
    del doc["receipts"]
    for member in doc["members"]:
        del member["receipts"]
    train.rewrite(doc)
    bare_train_head(rig, doc)
    before = train.path.read_bytes()
    result = train.land()
    refused(result, f"train_manifest_unreadable: {train.path}: receipts")
    assert result.stdout == ""
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()


def remove_recorded_stores(doc: dict) -> None:
    """Make a record from before train manifests recorded receipt stores."""
    del doc["receipts"]
    for member in doc["members"]:
        del member["receipts"]


def storeless_train(rig, state: str) -> Formed:
    train = Formed(rig, list(two_members(rig)))
    if state == "pending":
        as_pending(train)
    doc = train.doc()
    doc["state"] = state
    if state == "halted":
        doc["halt_reason"] = "ci_red"
    remove_recorded_stores(doc)
    train.rewrite(doc)
    return train


def assert_storeless_abort(train: Formed, reason: str, number: int) -> None:
    result = train.abort(reason)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [f"TRAIN aborted: train#{number} reason={reason} landed=none"]
    assert "merge-pr.sh" not in result.stdout
    doc = train.doc()
    assert doc["state"] == "aborted" and doc["abort_reason"] == reason
    assert "receipts" not in doc and all("receipts" not in member for member in doc["members"])
    assert not (train.rig.scratch / "single-family-docs-merges.log").exists()
    assert not train.rig.lock().exists()


def test_abort_accepts_a_storeless_formed_record_and_removes_the_lock(rig):
    assert_storeless_abort(storeless_train(rig, "formed"), "storeless", TRAIN_NUMBER)


def test_abort_accepts_a_storeless_landing_record_and_removes_the_lock(rig):
    assert_storeless_abort(storeless_train(rig, "landing"), "storeless", TRAIN_NUMBER)


def test_abort_accepts_a_storeless_halted_record_and_removes_the_lock(rig):
    assert_storeless_abort(storeless_train(rig, "halted"), "storeless", TRAIN_NUMBER)


def test_abort_accepts_a_storeless_pending_record_and_removes_the_lock(rig):
    assert_storeless_abort(storeless_train(rig, "pending"), "formation_interrupted", 0)


def test_abort_releases_a_storeless_aborted_record_and_removes_the_lock(rig):
    train = storeless_train(rig, "aborted")
    before = train.path.read_bytes()
    result = train.abort("release")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [f"TRAIN released: {train.id} (aborted)"]
    assert train.calls() == [] and train.path.read_bytes() == before
    assert not (rig.scratch / "single-family-docs-merges.log").exists()
    assert not rig.lock().exists()


def test_abort_releases_a_storeless_closed_record_and_removes_the_lock(rig):
    train = storeless_train(rig, "closed")
    before = train.path.read_bytes()
    result = train.abort("release")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [f"TRAIN released: {train.id} (closed)"]
    assert train.calls() == [] and train.path.read_bytes() == before
    assert not (rig.scratch / "single-family-docs-merges.log").exists()
    assert not rig.lock().exists()


@pytest.mark.parametrize("case, reason", [
    ("mixed", "receipts"),
    ("malformed home", "receipts"),
    ("malformed member", "member 1 receipts"),
])
def test_aborts_lenient_read_refuses_mixed_or_malformed_receipts(rig, case, reason):
    train = Formed(rig, list(two_members(rig)))
    doc = train.doc()
    if case == "mixed":
        del doc["receipts"]
        del doc["members"][0]["receipts"]
    elif case == "malformed home":
        remove_recorded_stores(doc)
        doc["receipts"] = "receipts"
    else:
        doc["members"][0]["receipts"] = None
    train.rewrite(doc)
    before = train.path.read_bytes()
    refused(train.abort("storeless"), f"train_manifest_unreadable: {train.path}: {reason}")
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()


def test_t28_a_store_less_copy_on_a_trailer_free_train_head_is_unreadable_at_land(rig):
    members, other = two_stores(rig)
    train = Formed(rig, members, flags=named(12, other))
    train.squash(1)
    # The train head rewritten with the same tree and no store trailers, and
    # T24's copy under B's parent with every `receipts` key removed: land
    # refuses the copy before any update-branch and prints no merge line.
    doc = train.doc()
    bare_train_head(rig, doc)
    scratch = other.parent
    copy = scratch / "trains" / train.id / "train.json"
    copy.parent.mkdir(parents=True, mode=0o700)
    del doc["receipts"]
    for member in doc["members"]:
        del member["receipts"]
    copy.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    copy.chmod(0o600)
    lock = scratch / "trains" / "open.json"
    lock.write_bytes(rig.lock().read_bytes())
    lock.chmod(0o600)
    before = copy.read_bytes()
    mark = len(rig.calls())
    result = rig.run("land", "--receipts", str(other), "--scratch", str(scratch), train.id)
    refused(result, f"train_manifest_unreadable: {copy}: receipts")
    assert result.stdout == ""
    assert [call for call in rig.calls()[mark:] if call[:2] == ["pr", "update-branch"]] == []
    assert copy.read_bytes() == before
    assert sorted(path.name for path in scratch.iterdir()) == ["receipts", "trains"]


@pytest.mark.parametrize("case", ["unknown", "duplicate", "empty dir", "no equals sign"])
def test_t9_member_receipts_grammar(rig, case):
    first, second = two_members(rig)
    other = rig.new_store("seat-b")
    flags = {
        "unknown": named(13, other),
        "duplicate": named(12, other) + named(12, other),
        "empty dir": (MEMBER_RECEIPTS, f"{url(12)}="),
        "no equals sign": (MEMBER_RECEIPTS, url(12)),
    }[case]
    result = rig.form(first, second, flags=flags)
    if case == "unknown":
        refused(result, f"train_member_receipts_unknown: {url(13)}")
    elif case == "duplicate":
        refused(result, f"train_member_receipts_duplicate: {url(12)}")
    else:
        assert result.returncode == 2, (result.stdout, result.stderr)
        assert FORM_USAGE in result.stderr
        assert "refused" not in result.stderr
    assert rig.calls() == []
    nothing_left(rig)


def docs_member(rig, number: int, store, *, families=("claude-empirical", "sol")) -> str:
    """A record-only docs pull request off main's tip, reviewed in `store` at the docs tier."""
    head = rig.branch(number, {f"roadmaps/{number}.md": "plan\n"})
    paths = rig.publish(number, head)
    for lane in families:
        rig.docs_receipt(number, head, paths, lane, store)
    return head


def serve_update(train):
    rig = train.rig
    (rig.dir / "update-runs").touch()
    subprocess.run([str(rig.bin / "gh"), "pr", "update-branch", "12", "--repo", SLUG],
                   env=rig.env(), capture_output=True, text=True, check=True)
    return rig.origin_git("rev-parse", "refs/heads/pr-12")


def refused_land(train, reason):
    before = train.path.read_bytes()
    result = train.land()
    line = refused(result, reason)
    assert not result.stdout and not update_calls(train)
    assert not [c for c in train.calls() if c[:2] == ("run", "cancel")]
    assert train.path.read_bytes() == before
    return line


@pytest.mark.parametrize("stage", ["form", "reviewed", "update"])
def test_wire1_pr1_ledger_required(rig, stage):
    one = rig.member(11, {"docs/one.md": "one\n"})
    partial = rig.ledger.store / "partial.db"
    shutil.copyfile(rig.db, partial)
    two = rig.member(12, {"notes/two.txt": "two\n"})
    members = [(url(11), one), (url(12), two)]
    if stage != "form":
        train = Formed(rig, members)
        train.squash(1)
    # The filesystem pair approves the reviewed head, never the update itself.
    rig.approve(12, two, ["notes/two.txt"], filesystem=True)
    if stage == "update":
        update = serve_update(train)
        assert update != two
        # Positive control: the old unrelated-update proof must select the
        # same approval the train recorded, or the regate comparison masks
        # a fallback to filesystem authority.
        files = rig.tmp / "compare.jsonl"
        pairs = json.loads((rig.dir / "files-12.json").read_text())
        files.write_text("".join(json.dumps(pair) + "\n" for pair in pairs))
        proof = subprocess.run(
            [sys.executable, "-I", str(rig.scripts / "review_receipts.py"), "unrelated",
             update, str(rig.store), "12", "--files", str(files), "--owner", "example",
             "--repo", "repo", "--approved-head", two, "--without-ci"],
            input=(rig.dir / "state-12.json").read_text(), env=rig.env(), capture_output=True, text=True,
        )
        assert proof.returncode == 0, (proof.stdout, proof.stderr)
        assert proof.stdout.startswith(f"ok unrelated approved={two} head={update} ")
    rig.db = str(partial)
    reason = "train_member_refused: #12 unrelated_update_refused: a unrelated_candidate_missing"
    if stage == "form":
        refused(rig.form(*members), reason)
        nothing_left(rig)
    else:
        refused_land(train, reason)


@pytest.mark.parametrize("failure,reason", [
    ("missing", "records_unavailable"), ("unreadable", "receipt_store_database_missing"),
    ("none", "ledger admission refused"),
])
def test_wire1_pr1_admission_failure(rig, failure, reason):
    members = two_members(rig)
    if failure == "missing":
        rig.db = None
    elif failure == "unreadable":
        rig.db = str(rig.ledger.store / "absent.db")
    else:
        rig.instrument("RG.gate.admit = lambda *args, **kwargs: None")
    refused(rig.form(*members), f"train_member_refused: #11 {reason}")
    nothing_left(rig)


@pytest.mark.parametrize("stage", ["form", "reviewed", "update"])
@pytest.mark.parametrize("outcome", ["owned", "refusal", "exception"])
def test_wire1_pr1_admission_lock(rig, stage, outcome):
    pairs = two_members(rig)
    options = ["--receipts", str(rig.store), "--scratch", str(rig.scratch)]
    if stage == "form":
        args = ["form", *options, *default_items(*pairs), *pairs[0], *pairs[1]]
    else:
        train = Formed(rig, pairs)
        train.squash(1)
        if stage == "update":
            serve_update(train)
        args = ["land", *options, train.id]
    if outcome == "refusal":
        rig.instrument("""
original_item = MergePrRecords.item
def item(self, subject):
    if subject.number == 12:
        RG.refusal.refuse("records_unavailable", "injected")
    return original_item(self, subject)
MergePrRecords.item = item
""")
    at = "admission" if outcome == "owned" else "released"
    with paused(rig, at, "admission-" + outcome, *args) as worker:
        [side] = rig.trains().glob("*/.lock")
        with side.open("rb") as contender:
            try:
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except BlockingIOError:
                acquired = False
            assert acquired == (outcome != "owned"), (stage, outcome, acquired)
        assert worker.poll() is None
        out, err = worker.communicate("resume\n", timeout=30)
        if outcome == "owned":
            assert worker.returncode == 0, (out, err)
        else:
            reason = "injected read failure" if outcome == "exception" else "records_unavailable"
            assert worker.returncode == 2 and reason in err and not out, (out, err)


def alter_receipt(rig, event, **fields):
    altered = rig.ledger.store / "altered.db"
    shutil.copyfile(rig.db, altered)
    with sqlite3.connect(altered) as db:
        db.execute("DROP TRIGGER events_no_update")
        db.execute("UPDATE events SET payload=? WHERE id=?",
                   (json.dumps(dict(event["payload"], **fields)), event["id"]))
    rig.db = str(altered)


@pytest.mark.parametrize("case,reason", [
    ("family", "receipt_one_family_only"), ("tier", "receipt_tier_below_diff"),
    ("document", "receipt_document_inconsistent"), ("block", "open_bug_unwaived"),
    ("harden", "hardening_missing"), ("cap", "review_round_not_granted"),
    ("rerun", "receipt_supersedes_invalid"), ("registration", "receipt_tier_below_diff"),
])
def test_wire1_pr1_policy(rig, case, reason):
    first = rig.member(11, {"one.md": "one\n"})
    path = {"registration": "scripts/merge_pr_context.py", "tier": "scripts/merge_pr_records.py"}.get(case, "src/app.py")
    head = rig.branch(12, {path: "x = 1\n"})
    paths = rig.publish(12, head)
    rig.approve(12, head, paths, filesystem=True)
    if case in ("tier", "registration"):
        for lane in ("sol", "claude-empirical"):
            code_receipt(rig, 12, head, paths, lane, 1)
    else:
        if case == "family":
            rig.receipt(12, head, paths, "codex", requested_model=SOL, requested_thinking="high")
        else:
            rig.receipt(12, head, paths, "claude-empirical")
        fields = {}
        if case in ("block", "harden"):
            block = case == "block"
            finding = dict(cell=case, file=path, line=1, description="Require bound evidence",
                           evidence="probed", reach="lane", breaks="gate" if block else "avail", cell_reason=None)
            fields.update(findings=[finding], cells=dict(block=int(block), harden=int(not block), nit=0),
                          open_bugs=int(block), verdict="changes_requested" if block else "approved")
        if case == "rerun":
            failed = records.receipt(head=head, verdict="crashed", changed_files_sha256=digest(paths))
            file, sha = rig.ledger.publish("pr-12-sol-r1", failed)
            rig.write_receipt(file, sha)
            fields["rerun_of"] = {"sha256": sha}
        rig.receipt(12, head, paths, "sol", **fields)
        if case == "cap":
            for n in (2, 3, 4):
                rig.receipt(12, head, paths, "sol", n)
        if case in ("document", "rerun"):
            event = rig.ledger.events("review.receipt")[-1]
            alter_receipt(rig, event, **({"base": "f" * 40} if case == "document" else {"supersedes": 1}))
    refused(rig.form((url(11), first), (url(12), head)), f"train_member_refused: #12 {reason}")
    nothing_left(rig)


@pytest.mark.parametrize("stage", ["form", "update"])
def test_wire1_pr1_fresh_context(rig, stage):
    pairs = two_members(rig)
    if stage == "update":
        train = Formed(rig, pairs)
        train.squash(1)
    before = rig.db
    alter_receipt(rig, rig.ledger.events("review.receipt")[-1], base="f" * 40)
    changed, rig.db = rig.db, before
    rig.instrument(f"""
project = MergePrRecords.approval_decision
def swap(self, item, key):
    decision = project(self, item, key)
    os.environ["LEDGER_DB"] = {changed!r}
    return decision
MergePrRecords.approval_decision = swap
""")
    if stage == "form":
        refused(rig.form(*pairs), "train_member_refused: #12 receipt_document_inconsistent")
        nothing_left(rig)
        return
    (rig.dir / "update-runs").touch()
    result = train.land()
    refused(result, "train_member_refused: #12 receipt_document_inconsistent")
    assert len(update_calls(train)) == 1 and not result.stdout
    assert not [c for c in train.calls() if c[:2] == ("run", "cancel")]
    assert "update_head" not in train.doc()["members"][1]


@pytest.mark.parametrize("stage", ["form", "reviewed", "update"])
def test_wire1_pr1_single_family_docs(rig, stage):
    other = rig.new_store("seat-b")
    one = rig.member(11, {"docs/one.md": "one\n"})
    two = docs_member(rig, 12, other, families=("claude-empirical",))
    members = [(url(11), one), (url(12), two)]
    if stage == "form":
        refused(rig.form(*members, flags=named(12, other)), "train_member_refused: #12 receipts_insufficient")
        nothing_left(rig)
        return
    partial = rig.ledger.store / "partial.db"
    shutil.copyfile(rig.db, partial)
    rig.docs_receipt(12, two, ["roadmaps/12.md"], "sol", other)
    train = Formed(rig, members, flags=named(12, other))
    train.squash(1)
    if stage == "update":
        serve_update(train)
    rig.db = str(partial)
    refused_land(train, "train_member_refused: #12 " + (
        "receipts_insufficient" if stage == "reviewed" else "unrelated_update_refused"))


def test_t13_a_second_land_after_the_update_is_recorded_prints_the_same_command(rig):
    members, other = two_stores(rig)
    train = Formed(rig, members, flags=named(12, other))
    train.squash(1)
    first = train.land()
    assert first.returncode == 0, (first.stdout, first.stderr)
    update = train.doc()["members"][1]["update_head"]
    assert first.stdout.splitlines() == [train.merge_line(12, update)]
    again = train.land()
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert again.stdout.splitlines() == [train.merge_line(12, update)]
    assert update_calls(train) == []


def test_t14_an_update_served_but_never_recorded_is_regated_at_its_head(rig):
    members, other = two_stores(rig)
    train = Formed(rig, members, flags=named(12, other))
    landed = train.squash(1)
    # update-branch reached GitHub; the land that asked for it died before recording it.
    served = subprocess.run([str(rig.bin / "gh"), "pr", "update-branch", "12", "--repo", SLUG], env=rig.env(),
                            capture_output=True, text=True)
    assert served.returncode == 0, served.stderr
    assert "update_head" not in train.doc()["members"][1]
    result = train.land()
    assert result.returncode == 0, (result.stdout, result.stderr)
    update = train.doc()["members"][1]["update_head"]
    assert commit_fields(rig, update)[0] == [members[1][1], landed]
    assert result.stdout.splitlines() == [train.merge_line(12, update)]
    assert update_calls(train) == []


def stale_two_store(rig) -> tuple:
    """#12 reviewed at X in store B, then updated with main to A: (train, B, X, A, its paths)."""
    other = rig.new_store("seat-b")
    reviewed = rig.branch(12, {"src/p.txt": TWENTY.replace("line10\n", "line10-pr\n")})
    rig.commit_main({"base.txt": "base updated\n"})
    head = rig.merge_main_into(12)
    paths = rig.publish(12, head)
    rig.approve(12, reviewed, paths, store=other)
    one = rig.member(11, {"docs/one.md": "one\n"})
    train = Formed(rig, [(url(11), one), (url(12), head)], flags=named(12, other))
    assert train.doc()["members"][1]["approved_head"] == reviewed
    train.squash(1)
    return train, other, reviewed, head, paths


def test_t18_a_stale_approved_member_is_regated_at_its_update_head_against_its_recorded_approval(rig):
    train, other, reviewed, head, _ = stale_two_store(rig)
    # The train head binds the recorded approval X, not the head A, in #12's token.
    assert head_message(rig, train.doc()["head"])[-2].endswith(f" #12={store_digest(other)}:{reviewed}")
    result = train.land()
    assert result.returncode == 0, (result.stdout, result.stderr)
    update = train.doc()["members"][1]["update_head"]
    assert commit_fields(rig, update)[0] == [head, rig.origin_main()]
    assert result.stdout.splitlines() == [train.merge_line(12, update)]


def test_wire1_pr1_approved_update(rig):
    train, other, reviewed, head, paths = stale_two_store(rig)
    serve_update(train)
    # The ledger gains an exact approval of A: the proof now approves A, not X.
    rig.approve(12, head, paths, store=other, round_number=2, round_order="enforced")
    refused_land(train, f"train_member_refused: #12 approved={head}, the train recorded {reviewed}; next: fix #12 ")
    assert "update_head" not in train.doc()["members"][1]


def test_wire1_pr1_store_unbound(rig):
    members, other = two_stores(rig)
    third = rig.new_store("seat-c")
    rig.approve(12, members[1][1], ["notes/two.txt"], store=third, filesystem=True)
    train = Formed(rig, members, flags=named(12, other))
    train.squash(1)
    doc = train.doc()
    doc["members"][1]["receipts"] = str(third)
    train.rewrite(doc)
    before = train.path.read_bytes()
    refused(train.land(), f"train_manifest_store_unbound: #12 recorded={store_digest(third)} "
                          f"trailer={store_digest(other)}")
    assert update_calls(train) == []
    assert train.path.read_bytes() == before


def test_t17_a_train_head_replaced_by_one_without_the_trailer_is_unbound_at_land(rig):
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    doc = train.doc()
    # The final tree on main, and no Train-Stores trailer.
    bare = rig.origin_git("commit-tree", doc["final_tree"], "-p", doc["main"], "-m", "train: #11 #12")
    rig.origin_git("update-ref", "refs/keep/bare", bare)
    set_train_pull(rig, headRefOid=bare)
    refused(train.land(), f"train_manifest_store_unbound: #11 recorded={store_digest(rig.store)} trailer=missing")


@pytest.mark.parametrize("case, reason", [
    ("home store empty", "receipts"),
    ("home store relative", "receipts"),
    ("home store not a string", "receipts"),
    ("home store missing", "receipts"),
    ("every store missing", "receipts"),
    ("member store missing", "member 2 receipts"),
    ("member store relative", "member 1 receipts"),
])
def test_the_stores_in_the_record_are_each_required_absolute_paths(rig, case, reason):
    train = Formed(rig, list(two_members(rig)))
    doc = train.doc()
    if case == "home store empty":
        doc["receipts"] = ""
    elif case == "home store relative":
        doc["receipts"] = "scratch/receipts"
    elif case == "home store not a string":
        doc["receipts"] = None
    elif case == "member store missing":
        del doc["members"][1]["receipts"]
    elif case == "member store relative":
        doc["members"][0]["receipts"] = "receipts"
    elif case == "home store missing":
        del doc["receipts"]
    else:
        del doc["receipts"]
        for member in doc["members"]:
            del member["receipts"]
    train.rewrite(doc)
    before = train.path.read_bytes()
    refused(train.land(), f"train_manifest_unreadable: {train.path}: {reason}")
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()


def test_a_train_pull_request_read_that_names_no_head_commit_refuses_before_any_update(rig):
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    set_train_pull(rig, headRefOid=KeyError)
    refused(train.land(), "train_pr_unreadable: #90 headRefOid=None")
    assert update_calls(train) == []


def test_wire1_pr1_approval_unbound(rig):
    members, other = two_stores(rig)
    train = Formed(rig, members, flags=named(12, other))
    train.squash(1)
    doc = train.doc()
    edited = rig.origin_main()
    doc["members"][1]["approved_head"] = edited
    train.rewrite(doc)
    before = train.path.read_bytes()
    result = train.land()
    refused(result, f"train_manifest_approval_unbound: #12 recorded={edited} trailer={members[1][1]}")
    assert result.stdout == ""
    assert update_calls(train) == []
    assert train.path.read_bytes() == before


def test_wire1_pr1_home_unbound(rig):
    members, other = two_stores(rig)
    train = Formed(rig, members, flags=named(12, other))
    train.squash(1)
    # The manifest and lock, copied under B's parent with only the home store changed to B.
    scratch = other.parent
    copy = scratch / "trains" / train.id / "train.json"
    copy.parent.mkdir(parents=True, mode=0o700)
    doc = train.doc()
    doc["receipts"] = str(other)
    copy.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    copy.chmod(0o600)
    lock = scratch / "trains" / "open.json"
    lock.write_bytes(rig.lock().read_bytes())
    lock.chmod(0o600)
    before = copy.read_bytes()
    mark = len(rig.calls())
    result = rig.run("land", "--receipts", str(other), "--scratch", str(scratch), train.id)
    refused(result, f"train_manifest_home_unbound: recorded={store_digest(other)} trailer={store_digest(rig.store)}")
    assert result.stdout == ""
    assert [call for call in rig.calls()[mark:] if call[:2] == ["pr", "update-branch"]] == []
    assert copy.read_bytes() == before
    assert sorted(path.name for path in scratch.iterdir()) == ["receipts", "trains"]


def test_wire1_pr1_approved_reviewed(rig):
    train, other, reviewed, head, paths = stale_two_store(rig)
    # Before land the ledger gains an exact approval of A, not the recorded X.
    rig.approve(12, head, paths, store=other, round_number=2, round_order="enforced")
    before = train.path.read_bytes()
    result = train.land()
    refused(result, f"train_member_refused: #12 approved={head}, the train recorded {reviewed}; next: fix #12 "
                    "and run land again, or abort the train: ")
    assert result.stdout == ""
    assert update_calls(train) == []
    assert train.path.read_bytes() == before


@pytest.mark.parametrize("shape", ["missing", "repeated", "malformed"])
def test_t26_a_train_head_whose_home_store_trailer_is_not_one_valid_line_is_unbound_at_land(rig, shape):
    members, other = two_stores(rig)
    train = Formed(rig, members, flags=named(12, other))
    doc = train.doc()
    lines = head_message(rig, doc["head"])
    home = f"Train-Home-Store: {store_digest(rig.store)}"
    assert lines[-1] == home
    lines = lines[:-1] + {
        "missing": [],
        "repeated": [home, home],
        "malformed": [f"Train-Home-Store: {store_digest(rig.store).upper()}"],
    }[shape]
    replaced = rig.origin_git("commit-tree", doc["final_tree"], "-p", doc["main"], "-m", "\n".join(lines))
    rig.origin_git("update-ref", "refs/keep/home", replaced)
    set_train_pull(rig, headRefOid=replaced)
    before = train.path.read_bytes()
    why = "missing" if shape == "missing" else "malformed"
    refused(train.land(), f"train_manifest_home_unbound: recorded={store_digest(rig.store)} trailer={why}")
    assert update_calls(train) == []
    assert train.path.read_bytes() == before


# LS4b: a member's row ids, given at form, reach that member's merge-pr.sh line
# as --items, through the manifest only (designs/LS4b/matrix.md).

ITEMS = "--member-items"
ITEMS_USAGE = "--member-items <PR URL>=<ID[,ID]> ..."


def items_flag(number: int, value: str) -> tuple:
    return (ITEMS, f"{url(number)}={value}")


def recorded_members(rig) -> list:
    [path] = rig.manifests()
    return json.loads(path.read_text())["members"]


@pytest.mark.parametrize("missing", [11, 12])
def test_wire1_pr1_missing_mapping(rig, missing):
    first, second = two_members(rig)
    other = 23 - missing
    result = rig.run("form", "--receipts", str(rig.store), "--scratch", str(rig.scratch),
                     *items_flag(other, f"pr-{other}"), *first, *second)
    refused(result, f"train_member_items_missing: {url(missing)}")
    assert not rig.calls() and not rig.trains().exists()


def items_grammar_program(source: Path = SOURCE) -> str:
    """merge-pr.sh's ITEMS_GRAMMAR_PY, found as test_merge_pr finds it; a missing one fails, never skips."""
    match = re.search(r"^ITEMS_GRAMMAR_PY='(.*?)'$", (source / "merge-pr.sh").read_text(), re.S | re.M)
    assert match is not None, f"no ITEMS_GRAMMAR_PY in {source / 'merge-pr.sh'}"
    return match.group(1)


def merge_pr_says(value: str, program: str) -> subprocess.CompletedProcess:
    """merge-pr.sh's own --items check of `value`, run as merge-pr.sh runs it."""
    return subprocess.run(["python3", "-I", "-c", program, value], capture_output=True, text=True)


def test_wire1_pr1_order_persisted(rig):
    first, second = two_members(rig)
    formed(rig.form(first, second, flags=items_flag(12, "pr-12,B,A")))
    members = recorded_members(rig)
    assert [m["items"] for m in members] == [["pr-11"], ["pr-12", "B", "A"]]


def test_wire1_pr1_unknown_mapping(rig):
    first, second = two_members(rig)
    line = refused(rig.form(first, second, flags=items_flag(13, "A")), "train_member_items_unknown: ")
    assert line == f"train_member_items_unknown: {url(13)}"
    assert rig.calls() == []
    nothing_left(rig)


def test_wire1_pr1_duplicate_mapping(rig):
    first, second = two_members(rig)
    line = refused(rig.form(first, second, flags=items_flag(12, "A") + items_flag(12, "pr-12")),
                   "train_member_items_duplicate: ")
    assert line == f"train_member_items_duplicate: {url(12)}"
    assert rig.calls() == []
    nothing_left(rig)


@pytest.mark.parametrize("value, reason", [
    pytest.param("", "items_value_missing", id="empty"),
    pytest.param("A,,B", "items_element_empty", id="element"),
    pytest.param("A,A", "items_id_duplicate", id="duplicate"),
    *[pytest.param(value, "items_id_invalid", id=name) for name, value in (
        ("room", "rm-A"), ("space", "A, B"), ("fix", "LS4-r2fix"), ("equals", "A=B"),
        ("later-room", "A,RM-x"), ("later-fix", "A,x-r3cifix"), ("infix", "A,x-fix-r2-rest"),
        ("at", "A@B"), ("plus", "A+B"), ("long", "A" * 129))],
])
def test_wire1_pr1_invalid_items(rig, value, reason):
    first, second = two_members(rig)
    line = refused(rig.form(first, second, flags=items_flag(12, value)), "train_member_items_invalid: ")
    assert line.startswith(f"train_member_items_invalid: #12 {reason}:")
    assert not rig.trains().exists()
    assert rig.calls() == []
    nothing_left(rig)


def test_ls4b_f6_member_items_with_no_equals_sign_is_a_usage_error(rig):
    first, second = two_members(rig)
    result = rig.form(first, second, flags=(ITEMS, url(12)))
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert FORM_USAGE in result.stderr
    assert "refused" not in result.stderr
    assert rig.calls() == []
    nothing_left(rig)


def test_ls4b_f7_a_dangling_member_items_flag_is_a_usage_error(rig):
    first, second = two_members(rig)
    result = rig.run("form", "--receipts", str(rig.store), "--scratch", str(rig.scratch),
                     *first, *second, ITEMS)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert FORM_USAGE in result.stderr
    assert "refused" not in result.stderr
    assert rig.calls() == []
    nothing_left(rig)


def test_ls4b_f8_the_value_is_split_at_the_first_equals_sign(rig):
    first, second = two_members(rig)
    line = refused(rig.form(first, second, flags=(ITEMS, f"{url(12)}=A=B")), "train_member_items_invalid: ")
    assert "items_id_invalid: 'A=B'" in line
    nothing_left(rig)


def test_ls4b_f9_a_refused_member_store_wins_over_refused_items(rig):
    other = rig.tmp / "seat-b" / "receipts"
    other.mkdir(parents=True)
    os.chmod(other, 0o755)
    first, second = two_members(rig)
    # No index: merge-pr.sh refuses this store; the items check comes after the stores'.
    line = refused(rig.form(first, second, flags=named(12, other) + items_flag(12, "rm-A")),
                   "train_member_store_refused: #12 receipt_index_missing: ")
    assert line.endswith(STORE_NEXT)
    assert rig.calls() == []
    nothing_left(rig)


def test_ls4b_f10_an_unknown_url_wins_over_its_refused_value(rig):
    first, second = two_members(rig)
    line = refused(rig.form(first, second, flags=items_flag(13, "rm-A")), "train_member_items_unknown: ")
    assert line == f"train_member_items_unknown: {url(13)}"
    nothing_left(rig)


def test_ls4b_f11_the_same_id_on_two_members_forms(rig):
    first, second = two_members(rig)
    formed(rig.form(first, second, flags=items_flag(11, "pr-11,A") + items_flag(12, "pr-12,A")))
    assert [member["items"] for member in recorded_members(rig)] == [["pr-11", "A"], ["pr-12", "A"]]


def test_ls4b_f12_items_are_in_no_trailer_and_not_in_the_train_pull_request_body(rig):
    first, second = two_members(rig)
    formed(rig.form(first, second, flags=items_flag(12, "pr-12,ZZITEM9")))
    [path] = rig.manifests()
    doc = json.loads(path.read_text())
    assert doc["members"][1]["items"] == ["pr-12", "ZZITEM9"]
    assert "ZZITEM9" not in rig.origin_git("cat-file", "commit", doc["head"])
    [create] = rig.pr_creates()
    assert "ZZITEM9" not in create[create.index("--body") + 1]
    assert head_message(rig, doc["head"])[-2:] == [
        f"Train-Stores: #11={store_digest(rig.store)}:{first[1]} #12={store_digest(rig.store)}:{second[1]}",
        f"Train-Home-Store: {store_digest(rig.store)}",
    ]


def train_with_items(rig, *flags) -> Formed:
    return Formed(rig, list(two_members(rig)), flags=flags)


def set_items(train: Formed, position: int, value, *, storeless: bool = False) -> bytes:
    """Rewrite member `position`'s items (1-based) as merge-pr.sh rewrites a record; the new bytes."""
    doc = train.doc()
    if storeless:
        remove_recorded_stores(doc)
    doc["members"][position - 1]["items"] = value
    train.rewrite(doc)
    return train.path.read_bytes()


@pytest.mark.parametrize("value", ["pr-12", None, [None], ["A,B"], ["A", "A"], ["x+y"]])
def test_wire1_pr1_invalid_manifest_items(rig, value):
    train = train_with_items(rig)
    before = set_items(train, 2, value)
    result = train.land()
    line = refused(result, "train_manifest_unreadable: ")
    assert line == f"train_manifest_unreadable: {train.path}: member 2 items"
    assert result.stdout == ""
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()


def test_ls4b_m2_recorded_items_merge_pr_refuses_are_unreadable_at_land(rig):
    train = train_with_items(rig)
    before = set_items(train, 2, ["rm-A"])
    result = train.land()
    line = refused(result, "train_manifest_unreadable: ")
    assert line == f"train_manifest_unreadable: {train.path}: member 2 items"
    assert result.stdout == ""
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()


def test_ls4b_m3_empty_recorded_items_are_unreadable_at_close(rig):
    train = train_with_items(rig)
    before = set_items(train, 1, [])
    line = refused(train.close(), "train_manifest_unreadable: ")
    assert line == f"train_manifest_unreadable: {train.path}: member 1 items"
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()


@pytest.mark.parametrize("stores", ["recorded", "absent"])
def test_ls4b_m4_abort_refuses_recorded_items_merge_pr_refuses(rig, stores):
    # Strict for abort too, on a record with stores and on one from before them.
    train = train_with_items(rig)
    before = set_items(train, 2, ["rm-A"], storeless=stores == "absent")
    line = refused(train.abort("ci_red"), "train_manifest_unreadable: ")
    assert line == f"train_manifest_unreadable: {train.path}: member 2 items"
    assert train.calls() == []
    assert train.path.read_bytes() == before and rig.lock().exists()


def test_ls4b_m5_valid_items_keep_aborts_store_less_leniency(rig):
    train = train_with_items(rig, *items_flag(12, "pr-12,A"))
    doc = train.doc()
    remove_recorded_stores(doc)
    train.rewrite(doc)
    assert_storeless_abort(train, "storeless", TRAIN_NUMBER)
    assert train.doc()["members"][1]["items"] == ["pr-12", "A"]


def test_wire1_pr1_order_command(rig):
    first, second = two_members(rig)
    train = Formed(rig, [first, second], flags=items_flag(11, "B,pr-11,A"))
    result = train.land()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [train.merge_line(11, first[1], items="B,pr-11,A")]


def test_ls4b_l3_each_line_carries_only_its_own_members_items(rig):
    first, second = two_members(rig)
    train = Formed(rig, [first, second], flags=items_flag(12, "B,pr-12"))
    one = train.land()
    assert one.stdout.splitlines() == [train.merge_line(11, first[1])], one.stderr
    train.squash(1)
    two = train.land()
    assert two.returncode == 0, (two.stdout, two.stderr)
    update = train.doc()["members"][1]["update_head"]
    assert two.stdout.splitlines() == [train.merge_line(12, update, items="B,pr-12")]


def test_ls4b_l4_the_printed_value_is_byte_equal_and_merge_pr_accepts_it(rig):
    value = "B,pr-11,A:x-z.w"
    first, second = two_members(rig)
    train = Formed(rig, [first, second], flags=items_flag(11, value))
    assert train.doc()["members"][0]["items"] == value.split(",")
    result = train.land()
    [line] = result.stdout.splitlines()
    assert shlex.split(line)[3:] == ["--items", value, "--train", str(train.path)]
    said = merge_pr_says(value, items_grammar_program())
    assert (said.returncode, said.stdout) == (0, "ok\n"), said.stderr


def test_ls4b_l5_the_update_head_line_carries_the_members_items(rig):
    members, other = two_stores(rig)
    train = Formed(rig, members, flags=named(12, other) + items_flag(12, "LS4b,pr-12"))
    train.squash(1)
    first = train.land()
    assert first.returncode == 0, (first.stdout, first.stderr)
    update = train.doc()["members"][1]["update_head"]
    assert update != members[1][1]
    assert first.stdout.splitlines() == [train.merge_line(12, update, items="LS4b,pr-12")]
    again = train.land()
    assert again.stdout.splitlines() == [train.merge_line(12, update, items="LS4b,pr-12")]
    assert update_calls(train) == []


def test_wire1_pr1_order_regates(rig):
    first, second = two_members(rig)
    train = Formed(rig, [first, second], flags=items_flag(12, "B,pr-12,A"))
    rig.instrument("""
original = RG.gate.admit
def capture(argv, **kwargs):
    with open(os.path.join(os.environ["TRAIN_TEST_DIR"], "inputs"), "a") as log:
        print(*argv, file=log)
    return original(argv, **kwargs)
RG.gate.admit = capture
""")
    # The landing record, written whole as merge-pr.sh writes it.
    train.squash(1)
    assert train.doc()["members"][1]["items"] == ["B", "pr-12", "A"]
    result = train.land()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert shlex.split(result.stdout)[3:5] == ["--items", "B,pr-12,A"]
    # land's own whole-record writes (update_requested, update_head) keep the key.
    doc = train.doc()
    assert "update_head" in doc["members"][1]
    assert doc["members"][1]["items"] == ["B", "pr-12", "A"]
    assert (rig.dir / "inputs").read_text().splitlines() == [
        f"check {url(12)} {sha} --items B,pr-12,A" for sha in (second[1], doc["members"][1]["update_head"])]


# Train IDs must also pass the narrower vendored grammar.

# test_merge_pr's PARITY_CORPUS, then values with more than one element.
ITEMS_PARITY_CORPUS = [
    "", "A", "a", "9", "LS4", "LS4a", "ls4", "A.B", "A:B", "A@B", "A+B", "A-B", "A_B", ".A", "_A", "-A",
    "+A", "A B", " A", "A ", "A\tB", "A/B", "A#B", "A~B", "Ä", "rm-A", "RM-A", "Rm-x", "rm", "rmA", "rm_A",
    "LS4-r2fix", "LS4-R2FIX", "LS4-r10reviewfix", "LS4-r3cifix", "LS4-r3fixed", "LS4-r2fix.x",
    "LS4-fix-r3", "A-fix-r1-more", "A-FIX-R9", "Afix-r1", "A" * 199, "A" * 200, "A" * 201, "A\nB",
    "A,B", "A,", ",A", "A,,B", "A,A", "A,B,A", "A,rm-B", "A, B", "A,B-r2fix", "A,b,a",
]


def test_wire1_pr1_roll_land_items_problem():
    """roll-land uses the shell grammar, not the narrower train admission grammar."""
    program = items_grammar_program()
    probe = """
import json, sys
sys.path.insert(0, sys.argv[1])
import train_pr
print(json.dumps([train_pr.items_problem(value) for value in json.load(sys.stdin)]))
"""
    done = subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(SOURCE)], text=True,
                          input=json.dumps(ITEMS_PARITY_CORPUS), capture_output=True)
    assert done.returncode == 0, done.stderr
    for value, problem in zip(ITEMS_PARITY_CORPUS, json.loads(done.stdout), strict=True):
        shell = merge_pr_says(value, program)
        assert shell.returncode in (0, 1), shell.stderr
        assert problem == (None if shell.returncode == 0 else shell.stdout.removesuffix("\n")), value


def test_wire1_pr1_grammar_intersection(rig):
    program = items_grammar_program()
    probe = """
import json, sys
sys.path.insert(0, sys.argv[1])
import train_pr
for value in json.load(sys.stdin):
    try:
        print(json.dumps(train_pr.parse_items(value)))
    except ValueError:
        print("null")
"""
    values = [*ITEMS_PARITY_CORPUS, "A" * 128, "A" * 129]
    done = subprocess.run([sys.executable, "-I", "-c", probe, str(rig.scripts)], text=True,
                          input=json.dumps(values), capture_output=True, check=True)
    assert len(done.stdout.splitlines()) == len(values)
    for value, line in zip(values, done.stdout.splitlines()):
        narrow = all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", s) for s in value.split(","))
        valid = narrow and merge_pr_says(value, program).returncode == 0
        assert json.loads(line) == (value.split(",") if valid else None), value


def test_ls4b_u1_form_s_usage_names_member_items(rig):
    result = rig.run("form")
    assert result.returncode == 2
    assert FORM_USAGE in result.stderr and ITEMS_USAGE in result.stderr
    # train-pr.sh's own usage, for a verb it does not know, names the flag too.
    other = rig.run("unknown")
    assert other.returncode == 2 and ITEMS_USAGE in other.stderr


# TRAIN-CANCELLED-DUP-RUN / TRAIN-FULL-TIER-LABEL1: the ci:full label's
# re-fire cancels the train's first CI run; the newer CI run on the same head
# supersedes it, so certify reads no TRAIN-RED for it, under the binding of the
# train's own branch once the head-branch list proves it is the train pull
# request's alone. Any other cancelled run is still red.
LATER_READY = "2026-11-02T12:00:09Z"
# The cancelled run's last update: after LATER_READY, so the re-fire's run was
# created while the cancelled run was alive.
CANCELLED_AT = "2026-11-02T12:00:20Z"
RED_701 = f"TRAIN-RED: train#{TRAIN_NUMBER} run=701 jobs=test suite"


def refire(train, cancelled=None, success=None) -> list:
    """train.green() with CI run 701 cancelled by the re-fire and CI run 705, created while it ran, green.

    Both are pull_request runs of the train's own branch; `cancelled` and
    `success` change either run's fields.
    """
    branch = train.doc()["branch"]
    runs = train.green()
    runs[0].update(conclusion="cancelled", jobs=[{"name": "test suite", "conclusion": "cancelled"}],
                   head_branch=branch, updated_at=CANCELLED_AT)
    runs[0].update(cancelled or {})
    later = make_run(705, train.head, CI_PATH, "CI", LATER_READY)
    later.update(head_branch=branch)
    later.update(success or {})
    runs.append(later)
    return runs


def superseded_ask(train) -> list:
    asks = train.asks()
    asks[0] = asks[0].replace("run=701 (CI)", "run=705 (CI)")
    return asks


def test_r9_a_cancelled_run_a_later_same_path_success_supersedes_certifies(rig):
    train = ReadyTrain(rig)
    rig.runs(refire(train))
    result = train.ready()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == superseded_ask(train)
    assert (f"roll-land: superseded: workflow run 701 (cancelled) is not judged: run 705, a later success of "
            f"{CI_PATH} on {train.head}, supersedes it") in result.stderr.splitlines(), result.stderr


def test_r10_a_lone_cancelled_run_is_still_red(rig):
    train = ReadyTrain(rig)
    runs = train.green()
    runs[0].update(conclusion="cancelled", jobs=[{"name": "test suite", "conclusion": "cancelled"}])
    rig.runs(runs)
    result = train.ready()
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [RED_701]
    assert "superseded:" not in result.stderr


@pytest.mark.parametrize("path", [None, ""])
def test_r11_a_cancelled_run_and_a_later_success_with_no_path_are_red(rig, path):
    train = ReadyTrain(rig)
    branch = train.doc()["branch"]
    runs = train.green()
    runs.append(dict(make_run(705, train.head, CI_PATH, "CI", conclusion="cancelled",
                              jobs=[{"name": "test suite", "conclusion": "cancelled"}]),
                     path=path, head_branch=branch, updated_at=CANCELLED_AT))
    runs.append(dict(make_run(706, train.head, CI_PATH, "CI", LATER_READY), path=path, head_branch=branch))
    rig.runs(runs)
    result = train.ready()
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [f"TRAIN-RED: train#{TRAIN_NUMBER} run=705 jobs=test suite"]
    assert "superseded:" not in result.stderr


@pytest.mark.parametrize("cancelled,success", [
    ({}, {"event": "push"}),
    ({}, {"event": "workflow_dispatch"}),
    ({"event": "push"}, {}),
    ({}, {"head_branch": "roll/other"}),
    ({}, {"head_repository": {"full_name": "fork/repo"}}),
    ({}, {"repository": {"full_name": "other/repo"}}),
    ({"run_attempt": 2}, {}),
    ({"updated_at": "2026-11-02T12:00:08Z"}, {}),
    # In the cancelled run's second with a lower id: created before it (a
    # same-second pair orders by run id, CI-ONE-RUN-PER-HEAD1).
    ({}, {"created_at": AFTER_READY, "id": 700}),
], ids=["r-push-event", "p4-success-workflow-dispatch", "p4-cancelled-push", "s-other-head-branch",
        "t-other-head-repository", "p5-other-repository", "p6-cancelled-attempt-2",
        "p7-success-after-the-cancelled-run-ended", "p7-success-at-its-creation"])
def test_r12_a_later_success_outside_the_bound_re_fire_leaves_the_cancelled_run_red(rig, cancelled, success):
    """P4 to P7 at certify: each rule keeps the cancelled run TRAIN-RED, exit 7."""
    train = ReadyTrain(rig)
    rig.runs(refire(train, cancelled, success))
    result = train.ready()
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [RED_701]
    assert "superseded:" not in result.stderr


@pytest.mark.parametrize("field", ["event", "head_branch"])
def test_r13_a_run_pair_missing_a_trigger_part_is_red(rig, field):
    """(u): a cancelled run and a later success that both lack event (or head_branch) are TRAIN-RED."""
    train = ReadyTrain(rig)
    runs = refire(train)
    del runs[0][field]
    del runs[-1][field]
    rig.runs(runs)
    result = train.ready()
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [RED_701]
    assert "superseded:" not in result.stderr


@pytest.mark.parametrize("sibling,problem", [
    ({"state": "open", "closed_at": None}, "pull request #91 also open on head branch {branch}"),
    ({"state": "closed", "closed_at": "2026-11-02T12:00:30Z"},
     "pull request #91 on head branch {branch} closed after READY (2026-11-02T12:00:30Z)"),
], ids=["p2-another-open", "p3-closed-after-ready"])
def test_r14_a_train_branch_another_pull_request_shares_leaves_the_cancelled_run_red(rig, sibling, problem):
    """P2, P3 at certify: the branch is not the train pull request's alone, so nothing is superseded."""
    train = ReadyTrain(rig)
    branch = train.doc()["branch"]
    rig.runs(refire(train))
    (rig.dir / "pulls-extra.json").write_text(json.dumps([{"number": 91, "head": {"ref": branch}, **sibling}]))
    result = train.ready()
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [RED_701]
    assert "superseded:" not in result.stderr
    assert (f"roll-land: supersession unproved: head branch {branch}: {problem.format(branch=branch)}; "
            "every cancelled run is judged") in result.stderr.splitlines(), result.stderr


@pytest.mark.parametrize("cancelled,success", [
    ({}, {"run_attempt": 2}),
    ({"pull_requests": []}, {"pull_requests": []}),
    ({"pull_requests": [{"number": 90}, {"number": 91}]}, {"pull_requests": [{"number": 90}, {"number": 91}]}),
    ({"pull_requests": [{"number": 91}]}, {"pull_requests": [{"number": 92}]}),
    # Created in the cancelled run's second with the higher id: created after it.
    ({}, {"created_at": AFTER_READY}),
], ids=["p6-success-attempt-2", "p8-empty", "p8-both", "p8-other-numbers", "same-second-higher-id"])
def test_r15_the_bound_re_fire_certifies_whatever_pull_requests_lists(rig, cancelled, success):
    """A re-run success still supersedes, and `pull_requests` is never read; a same-second
    success with the higher id supersedes through the shared superseded_cancelled."""
    train = ReadyTrain(rig)
    rig.runs(refire(train, cancelled, success))
    result = train.ready()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == superseded_ask(train)


def test_r16_certify_reads_the_head_branch_list_only_when_a_run_would_be_dropped(rig):
    train = ReadyTrain(rig)
    rig.runs(train.green())
    result = train.ready()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not [call for call in train.calls() if any("/pulls?" in str(arg) for arg in call)]


# TRAIN-PR-DELTA-CARRY1: a member the receipt gate admits on a delta carry
# (review_receipts' clauses 1-9: a GPT-family approval at A carried across a
# docs-only or test-only fix chain to a Claude-family round 2 at H) is marked
# in the manifest as `carry_delta`, and every `land` checks the mark against
# the live gate. The mark grants nothing.

CARRY_CODE = "src/app.py"
CARRY_DOC = "docs/guide.md"
CARRY_TEST = "tests/test_app.py"
CARRY_FIX = {
    "docs": {CARRY_DOC: "guide, fixed\n"},
    "tests": {CARRY_TEST: "def test_app():\n    assert 1 == 1\n"},
}


def code_receipt(rig, number: int, head: str, paths: list, lane: str, round_number: int) -> None:
    """A code-tier receipt in an enforced round, as the review runner writes one."""
    claude = lane == "claude-empirical"
    rig.receipt(number, head, paths, lane, round_number, round_order="enforced", tier="code",
                class_claimed="code", class_from_diff="code",
                served_model=SONNET if claude else SOL, requested_model=SONNET if claude else SOL_PIN,
                requested_effort="high" if claude else None, requested_thinking=None if claude else "high")


def carry_member(rig, number: int, kind: str) -> tuple:
    """Both families approve A; a `kind` fix makes H, which only Claude re-reviews in round 2: (A, H, paths)."""
    approved = rig.branch(number, {CARRY_CODE: "code\n", CARRY_DOC: "guide\n",
                                   CARRY_TEST: "def test_app():\n    assert True\n"})
    head = rig.branch(number, CARRY_FIX[kind], start=f"pr-{number}", message="fix")
    paths = rig.publish(number, head)
    code_receipt(rig, number, approved, paths, "claude-empirical", 1)
    code_receipt(rig, number, approved, paths, "sol", 1)
    code_receipt(rig, number, head, paths, "claude-empirical", 2)
    return approved, head, paths


def carry_members(rig, kind: str = "docs") -> tuple:
    """#11 with both families on its head, #12 on a `kind` delta carry: (members, A, H, paths)."""
    one = rig.member(11, {"notes/one.md": "one\n"})
    approved, head, paths = carry_member(rig, 12, kind)
    return [(url(11), one), (url(12), head)], approved, head, paths


def carry_note(train, kind, carried):
    evidence = train.doc()["members"][1]["carry_delta"]["evidence_sha256"]
    return f"train-pr: #12 lands on a delta carry: carry_delta={kind} carried={carried} evidence_sha256={evidence}"


def checked_marker(member, kind, carried):
    marker = member["carry_delta"]
    evidence = marker["evidence_sha256"]
    assert re.fullmatch("[0-9a-f]{64}", evidence)
    assert marker == {"kind": kind, "carried": carried, "evidence_sha256": evidence}
    return evidence


def body_rows(rig) -> list:
    """The member rows of the train pull request body form sent."""
    [create] = rig.pr_creates()
    body = create[create.index("--body") + 1]
    return [line for line in body.splitlines() if re.match(r"\| [0-9]+ \|", line)]


def test_carry_a_member_admitted_on_a_docs_delta_carry_is_marked_and_a_two_family_member_is_not(rig):
    members, approved, head, _ = carry_members(rig, "docs")
    match = formed(rig.form(*members))
    assert match["members"] == "#11,#12"
    manifest = json.loads(rig.manifests()[0].read_text())
    one, two = manifest["members"]
    assert "carry_delta" not in one and one["approved_head"] == one["head"]
    evidence = checked_marker(two, "docs", approved)
    assert two["approved_head"] == head
    # The pull request body names the carry; a member with none shows `-`.
    [create] = rig.pr_creates()
    body = create[create.index("--body") + 1]
    assert "| # | pull request | reviewed head | files | patch-id | expected tree | carry |" in body
    rows = body_rows(rig)
    assert rows[0].startswith(f"| 1 | {url(11)} | ") and rows[0].endswith(" | - |")
    assert rows[1].startswith(f"| 2 | {url(12)} | ") and rows[1].endswith(
        f" | docs from `{approved}` evidence `{evidence}` |")


def test_carry_a_test_only_delta_carry_records_kind_tests(rig):
    members, approved, _, _ = carry_members(rig, "tests")
    formed(rig.form(*members))
    manifest = json.loads(rig.manifests()[0].read_text())
    evidence = checked_marker(manifest["members"][1], "tests", approved)
    assert body_rows(rig)[1].endswith(f" | tests from `{approved}` evidence `{evidence}` |")


def test_carry_an_exact_and_a_stale_member_have_no_marker(rig):
    # The test_f9 shape: #12's receipts carry across a base update, not a delta carry.
    reviewed, head = stale_member(rig, base="other")
    one = rig.member(11, {"docs/one.md": "one\n"})
    formed(rig.form((url(11), one), (url(12), head)))
    manifest = json.loads(rig.manifests()[0].read_text())
    assert manifest["members"][1]["approved_head"] == reviewed
    assert ["carry_delta" in member for member in manifest["members"]] == [False, False]
    assert [row.endswith(" | - |") for row in body_rows(rig)] == [True, True]


@pytest.mark.parametrize("field", ["item", "key", "head", "direct", "approved_head", "kind", "carried", "evidence_sha256"])
def test_wire1_pr1_foreign_decision(rig, field):
    members = two_members(rig) if field == "direct" else carry_members(rig)[0]
    rig.instrument(f"""
from dataclasses import replace
project = MergePrRecords.approval_decision
def changed(self, item, key):
    result = project(self, item, key)
    if item != 'pr-12':
        return result
    field = {field!r}
    if field in ('kind', 'carried', 'evidence_sha256'):
        return replace(result, carry=replace(result.carry, **{{field: 'bad'}}))
    if field == 'direct':
        return replace(result, approved_head='a' * 40)
    if field == 'key':
        return replace(result, key=key.replace('#12:', '#11:'))
    if field == 'head':
        return replace(result, key=key[:-40] + 'a' * 40)
    return replace(result, **{{field: 'bad'}})
MergePrRecords.approval_decision = changed
""")
    reason = "substitution_key_mismatch" if field in ("item", "key", "head", "direct") else "evaluator_failed"
    refused(rig.form(*members), f"train_member_refused: #12 {reason}")
    nothing_left(rig)


@pytest.mark.parametrize("stage", ["reviewed", "update"])
@pytest.mark.parametrize("field", ["presence", "kind", "carried", "evidence_sha256"])
def test_wire1_pr1_changed_carry(rig, stage, field):
    if field == "presence":
        train = Formed(rig, list(two_members(rig)))
        train.squash(1)
        doc = train.doc()
        doc["members"][1]["carry_delta"] = {"kind": "none", "carried": "a" * 40, "evidence_sha256": "b" * 64}
    else:
        train, _, _, _ = carry_train(rig)
        doc = train.doc()
        doc["members"][1]["carry_delta"][field] = {
            "kind": "tests", "carried": "f" * 40, "evidence_sha256": "d" * 64}[field]
    train.rewrite(doc)
    if stage == "update":
        serve_update(train)
    refused_land(train, "train_member_carry_changed: #12 ")


def marked_train(rig) -> tuple:
    """A two-member train whose second member records `approved_head` and a valid marker: (train, doc)."""
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    doc = train.doc()
    doc["members"][1]["approved_head"] = second[1]
    doc["members"][1]["carry_delta"] = {"kind": "docs", "carried": "a" * 40, "evidence_sha256": "b" * 64}
    return train, doc


CARRY_NEAR_MISSES = [
    pytest.param({"kind": "docs", "carried": "a" * 40}, True, id="missing-evidence"),
    pytest.param({"kind": "docs", "carried": "a" * 40, "evidence_sha256": "B" * 64}, True, id="bad-evidence"),
    pytest.param({"kind": "Docs", "carried": "a" * 40}, True, id="kind-case"),
    pytest.param({"kind": "docs ", "carried": "a" * 40}, True, id="kind-trailing-space"),
    pytest.param({"kind": "code", "carried": "a" * 40}, True, id="kind-other"),
    pytest.param({"kind": "docs", "carried": "a" * 40, "at": "x"}, True, id="extra-key"),
    pytest.param({"kind": "docs", "carried": "a" * 39}, True, id="carried-39-hex"),
    pytest.param({"kind": "docs", "carried": "A" * 40}, True, id="carried-upper-case"),
    pytest.param({"kind": "docs"}, True, id="carried-missing"),
    pytest.param(None, True, id="null"),
    pytest.param(["docs", "a" * 40], True, id="list"),
    pytest.param({}, True, id="empty-object"),
    pytest.param({"kind": "docs", "carried": "a" * 40}, False, id="no-approved-head"),
]


@pytest.mark.parametrize("verb", ["land", "abort"])
def test_carry_a_malformed_marker_is_unreadable_under_land_and_abort(rig, verb):
    train, pristine = marked_train(rig)
    for case in CARRY_NEAR_MISSES:
        value, with_approved = case.values
        if isinstance(value, dict) and case.id != "missing-evidence":
            value = {"evidence_sha256": "b" * 64, **value}
        doc = json.loads(json.dumps(pristine))
        doc["members"][1]["carry_delta"] = value
        if not with_approved:
            del doc["members"][1]["approved_head"]
        train.rewrite(doc)
        before = train.path.read_bytes()
        result = train.land() if verb == "land" else train.abort("ci_red")
        line = refused(result, "train_manifest_unreadable: ")
        field = "carry_delta" if with_approved else "approved_head"
        assert line == f"train_manifest_unreadable: {train.path}: member 2 {field}", case.id
        assert result.stdout == "" and train.calls() == []
        assert train.path.read_bytes() == before and rig.lock().exists()


def test_carry_a_valid_marker_is_readable_under_abort(rig):
    train, doc = marked_train(rig)
    train.rewrite(doc)
    result = train.abort("ci_red")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["TRAIN aborted: train#90 reason=ci_red landed=none"]
    assert train.doc()["members"][1]["carry_delta"] == doc["members"][1]["carry_delta"]


def carry_train(rig, kind: str = "docs") -> tuple:
    """A formed train whose #12 rides a `kind` delta carry, #11 landed: (train, A, H, paths)."""
    members, approved, head, paths = carry_members(rig, kind)
    train = Formed(rig, members)
    checked_marker(train.doc()["members"][1], kind, approved)
    train.squash(1)
    return train, approved, head, paths


def carry_changed(result, recorded: str, gate: str) -> None:
    line = refused(result, "train_member_carry_changed: ")
    shape = lambda text: "absent" if text == "none" else text + ":[0-9a-f]{64}"
    assert re.match(f"train_member_carry_changed: #12 recorded={shape(recorded)} gate={shape(gate)}; "
                    "next: fix #12 and run land again, or abort the train: ", line), line
    assert result.stdout == ""


def test_carry_a_recorded_carry_the_live_gate_no_longer_names_refuses_before_any_update(rig):
    train, approved, head, paths = carry_train(rig)
    # After form, a GPT-family receipt on H: the gate now approves H exactly, with no carry.
    code_receipt(rig, 12, head, paths, "sol", 2)
    before = train.path.read_bytes()
    carry_changed(train.land(), f"docs:{approved}", "none")
    assert update_calls(train) == []
    assert train.path.read_bytes() == before


def test_carry_a_live_carry_with_no_recorded_marker_refuses_before_any_update(rig):
    train, approved, _, _ = carry_train(rig)
    # A train formed before markers, or one whose marker was deleted.
    doc = train.doc()
    del doc["members"][1]["carry_delta"]
    train.rewrite(doc)
    before = train.path.read_bytes()
    carry_changed(train.land(), "none", f"docs:{approved}")
    assert update_calls(train) == []
    assert train.path.read_bytes() == before


def test_carry_a_matching_marker_lands_at_the_reviewed_and_the_update_head_with_the_note(rig):
    train, approved, _, _ = carry_train(rig)
    first = train.land()
    assert first.returncode == 0, (first.stdout, first.stderr)
    update = train.doc()["members"][1]["update_head"]
    assert first.stdout.splitlines() == [train.merge_line(12, update)]
    assert first.stderr.splitlines() == [carry_note(train, "docs", approved)]
    # Again, starting at the recorded update head: only the second re-gate runs.
    again = train.land()
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert again.stdout.splitlines() == [train.merge_line(12, update)]
    assert again.stderr.splitlines() == [carry_note(train, "docs", approved)]
    assert update_calls(train) == []


@pytest.mark.parametrize("update", ["recorded", "unrecorded"])
def test_carry_a_live_carry_at_an_update_head_with_no_marker_refuses_before_cancel_write_and_line(rig, update):
    train, approved, head, _ = carry_train(rig)
    if update == "recorded":
        # A land at the reviewed head recorded the update head; then the marker is deleted.
        first = train.land()
        assert first.returncode == 0, (first.stdout, first.stderr)
        served = train.doc()["members"][1]["update_head"]
    else:
        # update-branch reached GitHub; the land that asked for it died before recording it.
        done = subprocess.run([str(rig.bin / "gh"), "pr", "update-branch", "12", "--repo", SLUG], env=rig.env(),
                              capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        served = json.loads((rig.dir / "state-12.json").read_text())["data"]["repository"]["pullRequest"][
            "headRefOid"]
        assert served != head and "update_head" not in train.doc()["members"][1]
    # The update's own run, still going: P5 would cancel it.
    rig.runs([{"id": 900, "name": "CI", "head_sha": served, "status": "in_progress", "conclusion": None}])
    doc = train.doc()
    del doc["members"][1]["carry_delta"]
    train.rewrite(doc)
    before = train.path.read_bytes()
    result = train.land()
    carry_changed(result, "none", f"docs:{approved}")
    assert [call for call in train.calls() if call[:2] == ("run", "cancel")] == []
    assert rig.run_list()[0]["status"] == "in_progress"
    assert train.path.read_bytes() == before
    assert update_calls(train) == []


def test_carry_close_names_the_carried_member_in_the_comment_and_the_line(rig):
    train, approved, _, _ = carry_train(rig)
    landed = train.land()
    assert landed.returncode == 0, (landed.stdout, landed.stderr)
    train.squash(2)
    doc = train.doc()
    result = train.close()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [
        f"TRAIN closed: train#90 landed=#11,#12 tree={doc['final_tree']} carried=#12:docs"]
    close_call = rig.calls()[-1]
    comment = close_call[close_call.index("--comment") + 1]
    assert "| # | pull request | reviewed head | merged head | landed | tree | carry |" in comment
    one, two = doc["members"]
    assert (f"| 1 | {one['url']} | `{one['head']}` | `{one['head']}` | `{one['landed']}` | "
            f"`{one['expected_tree']}` | - |") in comment
    assert (f"| 2 | {two['url']} | `{two['head']}` | `{two['update_head']}` | `{two['landed']}` | "
            f"`{two['expected_tree']}` | docs from `{approved}` evidence `{two['carry_delta']['evidence_sha256']}` |") in comment


def test_carry_a_train_with_no_carried_member_prints_what_it_printed_before(rig):
    first, second = two_members(rig)
    train = Formed(rig, [first, second])
    landed = train.land()
    assert landed.returncode == 0, (landed.stdout, landed.stderr)
    assert landed.stdout.splitlines() == [train.merge_line(11, first[1])] and landed.stderr == ""
    train.squash(1)
    updated = train.land()
    assert updated.returncode == 0, (updated.stdout, updated.stderr)
    update = train.doc()["members"][1]["update_head"]
    assert updated.stdout.splitlines() == [train.merge_line(12, update)] and updated.stderr == ""
    train.squash(2)
    doc = train.doc()
    closed = train.close()
    assert closed.returncode == 0, (closed.stdout, closed.stderr)
    assert closed.stdout == f"TRAIN closed: train#90 landed=#11,#12 tree={doc['final_tree']}\n"
    assert closed.stderr == ""


def update_fixture(rig):
    train = Formed(rig, list(two_members(rig)))
    tip = train.squash(1)
    doc = train.doc()
    # Both writers have a compatible change to make at this member.
    doc["state"] = "formed"
    train.rewrite(doc)
    member = doc["members"][1]
    head = rig.origin_git("commit-tree", member["expected_tree"], "-p", member["head"], "-p", tip, "-m", "update")
    (rig.dir / "update-oid").write_text(head)
    return train, tip, head


@pytest.mark.parametrize("route", ["coordinator", "reader"])
@pytest.mark.parametrize("stage", ["before", "owned"])
def test_cross_writer_snapshot(rig, route, stage):
    train, tip, head = update_fixture(rig)
    side = train.path.with_name(".lock")
    side.write_bytes(b"not a lease")
    os.utime(side, (1, 1))
    inode = side.stat().st_ino
    land = ["land", "--receipts", str(rig.store), "--scratch", str(rig.scratch), train.id]
    reader_first = (route == "reader") == (stage == "owned")
    sha = train.members[1][1] if reader_first else head
    reader = ["train-landing", sha, str(rig.store), "12", "--manifest", str(train.path)]

    def other():
        if route == "reader":
            return train.land()
        return subprocess.run([sys.executable, "-I", str(rig.scripts / "review_receipts.py"), *reader],
                              capture_output=True, text=True, env=rig.env(), timeout=10)

    with paused(rig, stage, route, *(reader if route == "reader" else land)) as worker:
        if stage == "owned":
            snapshot = train.path.read_bytes(), rig.calls(), rig.lock().read_bytes()
            lost = other()
            assert lost.returncode == 2 and "train_manifest_busy:" in lost.stderr + lost.stdout, lost
            assert snapshot == (train.path.read_bytes(), rig.calls(), rig.lock().read_bytes())
        else:
            done = other()
            assert done.returncode == 0, done
        output = resume(worker)
    if stage == "owned":
        done = other()
        assert done.returncode == 0, done
    assert {done.stdout.strip(), output.strip()} == {"ok", train.merge_line(12, head)}
    doc = train.doc()
    assert doc["state"] == "landing" and doc["members"][0]["landed"] == tip
    assert doc["members"][1]["update_requested"]["tip"] == tip
    assert doc["members"][1]["update_head"] == head
    assert side.stat().st_ino == inode and side.read_bytes() == b"not a lease"


@pytest.mark.parametrize("stage", ["pre-append", "post-append", "pre-rename", "post-rename"])
def test_crash_releases_complete_record(rig, stage):
    train = Formed(rig, list(two_members(rig)))
    before = train.doc()
    with paused(rig, stage, "coordinator", *abort_words(rig, train, "ci_red")) as worker:
        refused(train.abort(), "train_manifest_busy:")
        worker.kill()
        worker.wait(timeout=5)
    if stage == "post-rename":
        assert train.doc()["state"] == "aborted"
    else:
        assert train.doc() == before
    assert bool(train_log(rig)) == (stage != "pre-append")
    assert train.abort().returncode == 0
    assert train.doc()["state"] == "aborted" and not rig.lock().exists()
    assert len(closes(rig)) == 1 and len(rig.pushes()) == 2


@pytest.mark.parametrize("exit_kind", ["normal", "error"])
def test_live_worker_releases(rig, exit_kind):
    train = Formed(rig, list(two_members(rig)))
    with paused(rig, "released", "release", str(rig.scratch), train.id, exit_kind) as worker:
        result = train.abort()
        assert result.returncode == 0, result.stderr
        assert worker.poll() is None
        resume(worker)


@pytest.mark.parametrize("case", ["request", "remove", "leave", "close", "abort", "pending", "finished",
                                  "absent", "ready", "direct"])
def test_coordinator_exclusion(rig, case):
    train = all_landed(rig) if case == "close" else ReadyTrain(rig)
    verb = "abort"
    if case in ("request", "remove", "leave"):
        train.set_pull(isDraft=False)
        verb = "land"
        if case == "remove":
            doc = train.doc()
            doc["members"][0]["update_head"] = "e" * 40
            train.rewrite(doc)
        else:
            train.squash(1)
            if case == "leave":
                (rig.dir / "update-tree-wrong").write_text("12")
    elif case == "pending":
        as_pending(train)
    elif case == "absent":
        train.path.unlink()
    elif case == "finished":
        train.rewrite(dict(train.doc(), state="closed"))
    elif case in ("ready", "close"):
        verb = case
    side = train.path.with_name(".lock")
    before = train.path.read_bytes() if train.path.exists() else None
    marker, calls, pushes = rig.lock().read_bytes(), rig.calls(), rig.pushes()
    with side.open("rb") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        if case == "direct":
            result = rig.roll_land("--scratch", str(rig.scratch), "--repo", SLUG, "--train", train.id)
            roll_land_refused(result, "train_manifest_busy:")
        else:
            refused(getattr(train, verb)(), "train_manifest_busy:")
    assert (train.path.read_bytes() if train.path.exists() else None) == before
    assert (rig.lock().read_bytes(), rig.calls(), rig.pushes()) == (marker, calls, pushes)
    assert not train_log(rig) and not side.with_name("ready-baseline.json").exists()
    if case == "remove":
        assert train.land().returncode == 0 and "update_head" not in train.doc()["members"][0]


@pytest.mark.parametrize("change", ["none", "marker", "manifest"])
def test_concurrent_recovery_provision(rig, change):
    train_id = "20261101T010203Z-012abc"
    rig.trains().mkdir(mode=0o700)
    rig.lock().write_text(json.dumps({"id": train_id}))
    with paused(rig, "before", "coordinator", "abort", "--receipts", str(rig.store), "--scratch",
                str(rig.scratch), train_id, "--reason", "stuck") as worker:
        side = rig.trains() / train_id / ".lock"
        identity = side.stat()
        if change == "none":
            assert rig.train_command("abort", train_id, "--reason", "stuck").returncode == 0
        elif change == "marker":
            rig.lock().write_text(json.dumps({"id": "20261101T010203Z-123abc"}))
        else:
            side.with_name("train.json").write_text("{}")
        _, err = worker.communicate("resume\n", timeout=10)
        assert worker.returncode == 2, err
    assert ("train_manifest_unreadable:" if change == "manifest" else "train_not_open:") in err
    assert rig.lock().exists() == (change != "none") and os.path.samestat(identity, side.stat())
    assert not rig.calls() and not train_log(rig)


def test_generated_directory_collision(rig):
    first, second = two_members(rig)
    probe = """
import os, sys
sys.path.insert(0, sys.argv[1])
import train_pr
mkdir = os.mkdir
def collide(path, *args, **kw):
    if train_pr.TRAIN_ID.fullmatch(os.path.basename(path)):
        mkdir(path, 0o700)
    mkdir(path, *args, **kw)
os.mkdir = collide
sys.exit(train_pr.main(sys.argv[2:]))
"""
    result = subprocess.run([sys.executable, "-I", "-c", probe, str(rig.scripts), "form", "--receipts",
                             str(rig.store), "--scratch", str(rig.scratch), *default_items(first, second),
                             *first, *second],
                            env=rig.env(), capture_output=True, text=True, timeout=15)
    refused(result, "train_manifest_lock_unavailable:")
    [directory] = rig.trains().iterdir()
    assert directory.is_dir() and not list(directory.iterdir()) and not rig.calls()


@pytest.mark.parametrize("case", ["missing", "closed", "foreign", "other-dir", "other-inode", "mode", "unowned"])
def test_ready_handoff(rig, case):
    train = ReadyTrain(rig)
    root = train.path.parent
    side = root / ".lock"
    directory = root.stat()
    token = f"{directory.st_dev}:{directory.st_ino}:{root}"
    argv = ["bash", str(rig.scripts / "roll-land.sh"), "--scratch", str(rig.scratch), "--repo", SLUG,
            "--train", train.id, "--train-supervised"]
    if case == "foreign":
        foreign = rig.trains() / "20261101T010203Z-012abc"
        foreign.mkdir(mode=0o700)
        side = foreign / ".lock"
        side.touch(mode=0o600)
    if case == "other-dir":
        token = f"{directory.st_dev}:0:{root}"
    if case == "mode":
        side.chmod(0o644)
    with side.open("rb") as owner, side.open("rb") as other:
        fcntl.flock(owner, fcntl.LOCK_EX)
        if case == "other-inode":
            side.rename(root / "old")
            side.touch(mode=0o600)
        fd = (other if case == "unowned" else owner).fileno()
        if case != "missing":
            argv.append(f"{fd}:{token}")
        result = subprocess.run(argv, env=rig.env(), capture_output=True, text=True, timeout=10,
                                pass_fds=() if case == "closed" else (fd,))
    roll_land_refused(result, "train_manifest_busy:" if case == "unowned" else "train_manifest_lock_unavailable:")
    assert train.calls() == [] and train.pull()["isDraft"] and not train.baseline().exists()


# An executable barrier, not a timer. Each wrapped child reports whether it
# inherited this exact sidecar and waits on a second FIFO before proceeding.
CHILD = r'''
import os, select, sys
from pathlib import Path
tool = Path(__file__)
root = tool.parent.parent
args = sys.argv[1:]
target = (root / "target").read_text()
program = str(tool.with_suffix(".real"))
step = ""
if tool.name == "git" and "push" in args:
    step = "delete" if "--delete" in args else "push"
elif tool.name == "gh" and args[0] in ("pr", "run"):
    step = args[1]
elif tool.name == "python3":
    program = sys.executable
    if len(args) >= 6 and args[:2] == ["-I", "-c"]:
        if args[4] == "certify":
            step = "certify"
        elif args[-2] == str(root / "toolkit-copy/scripts"):
            step = "retire" if len(args) == 7 else "write"
if step and step == target:
    (root / "target").write_text("")
    [lock] = (root / "scratch" / "trains").glob("*/.lock")
    found = False
    for fd in range(3, 256):
        try:
            info = os.fstat(fd)
        except OSError:
            continue
        if os.path.samestat(info, lock.stat()):
            found = True
            break
    with (root / "arrived").open("wb") as notify:
        notify.write(b"1" if found else b"0")
    with (root / "go").open("rb") as go:
        assert select.select([go], [], [], 20)[0] and go.read(1) == b"x"
    if step == "push":
        # The supervisor is dead. Its communicate() cannot wait for this
        # child; acknowledge the actual push and last close separately.
        import subprocess
        result = subprocess.run([program, *args], capture_output=True)
        if found:
            os.close(fd)
        with (root / "arrived").open("wb") as notify:
            notify.write(b"d" if result.returncode == 0 else b"f")
        sys.exit(result.returncode)
os.execv(program, [program, *args])
'''


@contextmanager
def child_barrier(rig, step, command):
    (rig.tmp / "target").write_text(step)
    # Only the executable performing this step needs the descriptor probe.
    name = {"push": "git", "delete": "git", "retire": "python3",
            "write": "python3", "certify": "python3"}.get(step, "gh")
    path = rig.bin / name
    if name != "python3":
        path.rename(path.with_suffix(".real"))
    path.write_text(f"#!{sys.executable}\n" + CHILD)
    path.chmod(0o755)
    for name in ("arrived", "go"):
        os.mkfifo(rig.tmp / name)
    arrived = os.open(rig.tmp / "arrived", os.O_RDWR | os.O_NONBLOCK)
    go = os.open(rig.tmp / "go", os.O_RDWR | os.O_NONBLOCK)
    try:
        with subprocess.Popen(command, env=rig.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) as parent:
            try:
                assert select.select([arrived], [], [], 25)[0], step
                inherited = os.read(arrived, 1)
                yield parent, inherited
            finally:
                os.write(go, b"x")
                parent.output, parent.errors = parent.communicate(timeout=25)
                if step == "push":
                    assert select.select([arrived], [], [], 20)[0], "push child did not settle"
                    assert os.read(arrived, 1) == b"d", "push failed"
    finally:
        os.close(go)
        os.close(arrived)


@pytest.mark.parametrize("step", ["push", "create", "close", "delete", "update-branch", "cancel"])
def test_mutator_lifetime(rig, step):
    members = list(two_members(rig))
    options = ["--receipts", str(rig.store), "--scratch", str(rig.scratch)]
    if step in ("push", "create"):
        args = ["form", *options, *default_items(*members), *members[0], *members[1]]
    else:
        train = Formed(rig, members)
        args = abort_words(rig, train, "ci_red")
        if step in ("update-branch", "cancel"):
            train.squash(1)
            (rig.dir / "update-runs").touch()
            args = ["land", *options, train.id]
    with child_barrier(rig, step, ["bash", str(rig.scripts / "train-pr.sh"), *args]) as (parent, inherited):
        train_id = json.loads(rig.lock().read_text())["id"]
        if step == "push":
            parent.kill()
            assert parent.wait(timeout=5) == -9
        refused(rig.train_command("abort", train_id, "--reason", "contender"), "train_manifest_busy:")
        assert inherited == b"1", step
    if step == "push":
        assert rig.train_refs() == [f"refs/heads/train/{train_id}"]
        retry = rig.train_command("abort", train_id, "--reason", "interrupted")
        assert retry.returncode == 0, retry.stderr
        assert not rig.train_refs() and not rig.lock().exists()
    else:
        assert parent.returncode == 0, parent.errors


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("step", ["retire", "ready", "write", "certify"])
def test_ready_lifetime(rig, direct, step):
    train = ReadyTrain(rig)
    train.baseline().write_text("prior")
    rig.runs(train.green())
    before = train.path.read_bytes()
    command = ["bash", str(rig.scripts / "train-pr.sh"), *ready_words(rig, train)]
    if direct:
        command = ["bash", str(rig.scripts / "roll-land.sh"), "--scratch", str(rig.scratch),
                   "--repo", SLUG, "--train", train.id]
    with child_barrier(rig, step, command) as (parent, inherited):
        refused(train.close(), "train_manifest_busy:")
        refused(train.abort(), "train_manifest_busy:")
        assert inherited == b"1", step
        if step == "retire":
            assert train.baseline().read_text() == "prior"
        elif step == "certify":
            assert json.loads(train.baseline().read_text()) == {"ready_head": train.head}
        else:
            assert not train.baseline().exists()
    assert parent.returncode == 0, parent.errors
    assert parent.output.splitlines() == train.asks() and train.path.read_bytes() == before


@pytest.mark.parametrize("step", ["retire", "write"])
def test_ready_rejects_rebound_baseline(rig, step):
    train = ReadyTrain(rig)
    train.baseline().write_text("prior")
    command = ["bash", str(rig.scripts / "train-pr.sh"), *ready_words(rig, train)]
    with child_barrier(rig, step, command) as (parent, inherited):
        assert inherited == b"1"
        directory = train.path.parent
        old = rig.tmp / "displaced"
        directory.rename(old)
        directory.mkdir(mode=0o700)
        (old / ".lock").rename(directory / ".lock")
        if step == "retire":
            train.baseline().write_text("unrelated")
    assert parent.returncode == 2 and "train_manifest_lock_unavailable:" in parent.errors, parent.errors
    if step == "retire":
        assert train.baseline().read_text() == "unrelated" and train.pull()["isDraft"]
    else:
        assert not train.baseline().exists()


@pytest.mark.parametrize("verb", ["train-landed", "train-unconfirmed"])
@pytest.mark.parametrize("halt", [True, False])
def test_reader_holds_through_rename(rig, verb, halt):
    train = Formed(rig, list(two_members(rig)))
    tip = interrupted_landing(rig, train, tree=train.doc()["final_tree"] if halt else None)
    args = [verb, train.members[0][1], str(rig.store), "11", "--manifest", str(train.path),
            "--owner", "example", "--repo", "repo"]
    if verb == "train-unconfirmed":
        args.extend(["--stage", "train_landed_interrupted"])
    with paused(rig, "pre-rename", "reader", *args) as worker:
        refused(train.abort(), "train_manifest_busy:")
        assert train.doc()["state"] == "landing" and "landed" not in train.doc()["members"][0]
        out, err = worker.communicate("resume\n", timeout=10)
        assert worker.returncode == (5 if halt else 0), (out, err)
    if halt:
        assert train.doc()["state"] == "halted" and "halted" in train_log(rig)
    else:
        assert train.doc()["members"][0]["landed"] == tip and tip in train_log(rig)
