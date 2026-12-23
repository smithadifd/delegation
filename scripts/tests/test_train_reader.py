"""review_receipts.py's train reader (L1-L8) and its train verbs, with the
condition (e) refactor pins that ride with them. merge-pr.sh refuses --train
(train_merge_unsupported), so no case here runs it: each calls the verbs.

The fixtures model one fixed train, #50, over three members: #11
(`roadmaps/one.md`, its reviewed head A1 already contains main's tip M), #12
(`skills/two/tool.py`, A2 based on an older base) and #13 (`docs/three.md`, A3
likewise). The commits are real: a bare repository holds M, the reviewed
heads, the predicted trees E1..E3 (`git merge-tree`), the train head H_T
(tree E3, one parent M), the squashes L1 and L2 main gains as members land,
and GitHub's update merges H2 = merge(A2, L1) and H3 = merge(A3, L2). A stub
`gh` serves the pull requests, workflow runs and refs from `world.json` and
the bare repository, and its `pr merge` squashes the head onto main there, so
the landed tree the reader reads back after the merge is a real one.
"""

from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

import pytest

import receipt_rig


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(os.environ.get("MERGE_PR_UNDER_TEST", ROOT / "scripts" / "merge-pr.sh"))
REPOSITORY_URL = "https://github.com/example/repo.git"
TRAIN_ID = "20261101T120000Z-abc123"
TRAIN_PR = 50
READY = "2026-10-25T10:00:00Z"
AFTER = "2026-10-25T10:01:00Z"
BEFORE = "2026-10-25T09:59:00Z"
FILES = {11: "roadmaps/one.md", 12: "skills/two/tool.py", 13: "docs/three.md"}
TIERS = {11: "docs", 12: "code", 13: "docs"}
OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
# The sol lane's served model and the pin the runner records as its
# requested_model (review_receipts.MODELS["sol"]).
SOL = "gpt-6.1-sol"
SOL_PIN = "openai-codex/gpt-6.1-sol"
# The exit status of `train-landed` and `train-unconfirmed` when they halt the train.
TRAIN_HALTED = 5
WORDS = {"docs": (SONNET, "medium", "low"), "code": (SONNET, "high", "high")}

CI = (".github/workflows/ci.yml", "CI")
SKILLS = (".github/workflows/skills-ci.yml", "Skills CI")
LINT = (".github/workflows/lint.yml", "lint")
ADMISSION_STEP = "Long tier: gate reads this head"
SKILLS_JOBS = [
    {"name": "skills lints", "conclusion": "success",
     "steps": [{"name": ADMISSION_STEP, "conclusion": "success"}]},
    {"name": "test", "conclusion": "success", "steps": []},
]

WORKFLOWS = {
    ".github/workflows/ci.yml": (
        "name: CI\non:\n  pull_request:\n    types: [opened, synchronize, reopened, ready_for_review]\n"
        "    paths:\n      - 'scripts/**'\n      - 'skills/**'\n"
        "jobs:\n  test:\n    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n"
    ),
    ".github/workflows/skills-ci.yml": (
        "name: Skills CI\non:\n  pull_request:\n    types: [opened, synchronize, reopened, ready_for_review]\n"
        "    branches: [main]\n    paths:\n      - 'skills/**'\n"
        "jobs:\n  lint:\n    name: skills lints\n    runs-on: ubuntu-latest\n"
        "    steps: [{name: 'Long tier: gate reads this head', run: 'true'}]\n"
        "  test:\n    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n"
    ),
    ".github/workflows/lint.yml": (
        "name: lint\non:\n  pull_request:\n    types: [opened, synchronize, reopened, ready_for_review]\n"
        "    branches: [main]\n"
        "jobs:\n  lint:\n    runs-on: ubuntu-latest\n    steps: [{run: 'true'}]\n"
    ),
    # Skills CI's long tier: `test` is long, and `skills lints` admits a run.
    ".github/skills-suite-inventory.txt": "test\tscripts/tests/test_review_run.py\tlong\n",
}

GH_STUB = r"""#!/usr/bin/env python3
import json, os, re, subprocess, sys
from pathlib import Path

root = Path(os.environ["MERGE_TEST_DIR"])
args = sys.argv[1:]
with (root / "gh.log").open("a") as handle:
    handle.write(json.dumps(args) + "\n")
world = json.loads((root / "world.json").read_text())


origin = os.environ["MERGE_TEST_REPOSITORY"]
real_git = os.environ["MERGE_TEST_REAL_GIT"]
ENV = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
ENV.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "GitHub", "GIT_AUTHOR_EMAIL": "noreply@github.com",
            "GIT_COMMITTER_NAME": "GitHub", "GIT_COMMITTER_EMAIL": "noreply@github.com"})


def git(*argv):
    return subprocess.run([real_git, "--git-dir", origin, *argv], capture_output=True, text=True,
                          check=True, env=ENV).stdout.strip()


def emit(doc, status=0):
    print(json.dumps(doc))
    raise SystemExit(status)


def field(prefix):
    for arg in args:
        if arg.startswith(prefix):
            return arg[len(prefix):]
    return None


if args[:2] == ["api", "graphql"]:
    query = field("query=")
    number = field("number=")
    pr = world["prs"][number]
    if "mergeCommit" in query:
        # The reviewed-head reader's read: GitHub's state, head and squash commit.
        squashed = root / ("merged-%s" % number)
        commit = None
        if squashed.exists():
            commit = {"oid": squashed.read_text(), "message": (root / ("merge-message-%s" % number)).read_text()}
        emit({"data": {"repository": {"pullRequest": {
            "state": "MERGED" if squashed.exists() else "OPEN", "headRefOid": pr["head"], "mergeCommit": commit,
        }}}})
    if "headRefName labels" in query:
        emit({"data": {"repository": {"pullRequest": {
            "headRefName": pr["branch"],
            "labels": {"totalCount": len(pr["labels"]), "nodes": [{"name": name} for name in pr["labels"]]},
            "headRepository": {"nameWithOwner": "example/repo"}, "headRefOid": pr["head"],
        }}}})
    if "mergeable" in query:
        emit({"data": {"repository": {"pullRequest": {"mergeable": pr.get("mergeable", "MERGEABLE")}}}})
    merged = (root / ("merged-%s" % number)).exists()
    if merged and world.get("state_status_after_merge"):
        print("gh: HTTP 502", file=sys.stderr)
        raise SystemExit(1)
    reads = [line for line in (root / "gh.log").read_text().splitlines()
             if "headRefOid baseRefName" in line and '"number=%s"' % number in line]
    body = pr.get("body2", "ok") if len(reads) >= 2 else "ok"
    emit({"data": {"repository": {"defaultBranchRef": {"name": "main"}, "pullRequest": {
        "headRefOid": pr["head"], "baseRefName": "main", "baseRefOid": pr["base_oid"],
        "state": pr.get("state") or ("MERGED" if merged else "OPEN"), "isDraft": pr.get("draft", False),
        "body": body,
        "changedFiles": len(pr["files"]),
    }}}})
if args[:2] == ["api", "--jq"]:
    compare = re.fullmatch(r"repos/example/repo/compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})", args[-1])
    for pr in world["prs"].values():
        if compare is not None and compare.groups() == (pr["base_oid"], pr["head"]):
            for pair in pr["files"]:
                print(json.dumps(pair))
            raise SystemExit(0)
    print("gh: Not Found (HTTP 404)", file=sys.stderr)
    raise SystemExit(1)
if args[:1] == ["api"] and "/timeline?" in args[-1]:
    number = re.search(r"/issues/([0-9]+)/timeline", args[-1]).group(1)
    ready = world["prs"][number].get("ready", "2026-10-25T10:00:00Z")
    emit([[{"event": "ready_for_review", "created_at": ready}]])
if args[:1] == ["api"] and "/actions/runs?" in args[-1]:
    sha = re.search(r"head_sha=([0-9a-f]{40})", args[-1]).group(1)
    # A run is a pull_request run of the pull request whose head it is, unless the world says otherwise.
    branches = [pr["branch"] for pr in world["prs"].values() if pr["head"] == sha]
    runs = [{"event": "pull_request", "head_branch": branches[0] if branches else None,
             "head_repository": {"full_name": "example/repo"}, "repository": {"full_name": "example/repo"},
             **run} for run in world["runs"].get(sha, [])]
    emit([{"workflow_runs": runs}])
if args[:1] == ["api"] and re.match(r"repos/example/repo/pulls\?", args[-1]):
    # The direct path's head-branch read: every pull request on the branch the query names.
    from urllib.parse import parse_qs, urlsplit
    head = parse_qs(urlsplit(args[-1]).query).get("head", [""])[0]
    emit([[{"number": int(number), "state": "open", "closed_at": None,
            "head": {"ref": pr["branch"], "repo": {"full_name": "example/repo"}}}
           for number, pr in world["prs"].items() if "example:" + pr["branch"] == head]])
if args[:1] == ["api"] and re.search(r"/actions/runs/[0-9]+/jobs\?", args[-1]):
    run_id = re.search(r"/actions/runs/([0-9]+)/jobs", args[-1]).group(1)
    emit([{"jobs": world["jobs"].get(run_id, [{"name": "test", "conclusion": "success", "steps": []}])}])
if args == ["api", "repos/example/repo/git/ref/heads/main"]:
    if world.get("ref_status"):
        print("gh: HTTP 502", file=sys.stderr)
        raise SystemExit(1)
    tip = git("rev-parse", "refs/heads/main")
    moved = root / "main-moved"
    if world.get("move_main") and not moved.exists() and any(root.glob("merged-*")):
        # Another merge lands on main once, after this member's: same tree, one parent, the tip it moved from.
        child = git("commit-tree", "%s^{tree}" % tip, "-p", tip, "-m", "same-tree merge")
        git("update-ref", "refs/heads/main", child, tip)
        moved.write_text(child)
        if world["move_main"] == "before_read":
            tip = child
    emit({"ref": "refs/heads/main", "object": {"sha": tip, "type": "commit"}})
if len(args) == 2 and args[0] == "api" and args[1].startswith("repos/example/repo/compare/main..."):
    sha = args[1].rsplit("...", 1)[1]
    tip = git("rev-parse", "refs/heads/main")
    behind = world.get("behind")
    if behind is None:
        behind = int(git("rev-list", "--count", "%s..%s" % (sha, tip)))
    ahead = int(git("rev-list", "--count", "%s..%s" % (tip, sha)))
    status = "ahead" if behind == 0 and ahead else ("identical" if behind == 0 else "diverged")
    emit({"status": status, "ahead_by": ahead, "behind_by": behind, "total_commits": ahead,
          "base_commit": {"sha": tip}, "files": [], "commits": []})
if args[:2] == ["pr", "merge"]:
    number = args[2].rsplit("/", 1)[1]
    pr = world["prs"][number]
    status = int(world.get("merge_status", 0))
    pinned = args[args.index("--match-head-commit") + 1]
    if status or pinned != pr["head"]:
        print("GraphQL: Head branch was modified. Review and try the merge again.", file=sys.stderr)
        raise SystemExit(status or 1)
    tree = world.get("squash_tree", {}).get(number) or git("rev-parse", "%s^{tree}" % pinned)
    tip = git("rev-parse", "refs/heads/main")
    message = "squash #%s" % number
    if "--body" in args:
        message += "\n\n" + args[args.index("--body") + 1]
    squash = git("commit-tree", tree, "-p", world.get("squash_parent") or tip, "-m", message)
    git("update-ref", "refs/heads/main", squash, tip)
    (root / ("merge-message-%s" % number)).write_text(message)
    (root / ("merged-%s" % number)).write_text(squash)
    if world.get("merge_status_after"):
        print("gh: the connection dropped after the merge request", file=sys.stderr)
    raise SystemExit(int(world.get("merge_status_after", 0)))
print("gh stub: unexpected call %r" % (args,), file=sys.stderr)
raise SystemExit(97)
"""

# A confined lane cannot read the process table; no test may need it.
PS_STUB = "#!/bin/sh\necho 'ps: Operation not permitted' >&2\nexit 1\n"

GIT_STUB = r"""#!/usr/bin/env python3
import os, sys
args = [os.environ["MERGE_TEST_REPOSITORY"] if arg == "https://github.com/example/repo.git" else arg
        for arg in sys.argv[1:]]
real = os.environ["MERGE_TEST_REAL_GIT"]
os.execv(real, [real, *args])
"""


def run_git(*args, cwd=None):
    environ = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(
        [*receipt_rig.GIT, *args], cwd=cwd, check=True, capture_output=True, text=True, env=environ
    ).stdout.strip()


def digest(paths) -> str:
    return hashlib.sha256(b"".join(p.encode("utf-8") + b"\0" for p in sorted(set(paths)))).hexdigest()


def store_digest(store) -> str:
    """A store's Train-Stores token, computed here: sha256 of its resolved path."""
    return hashlib.sha256(os.path.realpath(store).encode("utf-8")).hexdigest()


def build_template(base: Path) -> dict:
    """The bare repository every test copies, and its commits by name."""
    origin = base / "origin.git"
    work = base / "work"
    run_git("init", "-q", "--bare", "-b", "main", str(origin))
    run_git("init", "-q", "-b", "main", str(work))
    for relative, text in {**WORKFLOWS, "base.txt": "base\n"}.items():
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        (work / relative).write_text(text)

    def commit(message):
        run_git("add", "-A", cwd=work)
        run_git("commit", "-q", "-m", message, cwd=work)
        return run_git("rev-parse", "HEAD", cwd=work)

    def write(relative, text):
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        (work / relative).write_text(text)

    o = {}
    o["B"] = commit("base")
    write("base.txt", "base\nmain advance\n")
    o["M"] = commit("main advance")
    run_git("switch", "-q", "-c", "m1", o["M"], cwd=work)
    write(FILES[11], "# one\n")
    o["A1"] = commit("member one")
    run_git("switch", "-q", "-c", "m2", o["B"], cwd=work)
    write(FILES[12], "print('two')\n")
    o["A2"] = commit("member two")
    run_git("switch", "-q", "-c", "m3", o["B"], cwd=work)
    write(FILES[13], "# three\n")
    o["A3"] = commit("member three")

    def tree_of(commit_oid):
        return run_git("rev-parse", "%s^{tree}" % commit_oid, cwd=work)

    def merge_tree(ours, theirs):
        return run_git("merge-tree", "--write-tree", ours, theirs, cwd=work).splitlines()[0]

    def commit_tree(tree, *parents, message="commit"):
        argv = ["commit-tree", tree]
        for parent in parents:
            argv += ["-p", parent]
        return run_git(*argv, "-m", message, cwd=work)

    def update_merge(ours, theirs):
        run_git("switch", "-q", "--detach", ours, cwd=work)
        run_git("merge", "-q", "--no-edit", "--no-ff", theirs, cwd=work)
        return run_git("rev-parse", "HEAD", cwd=work)

    o["E1"] = merge_tree(o["M"], o["A1"])
    c1 = commit_tree(o["E1"], o["M"], message="candidate 1")
    o["E2"] = merge_tree(c1, o["A2"])
    c2 = commit_tree(o["E2"], c1, message="candidate 2")
    o["E3"] = merge_tree(c2, o["A3"])
    o["HT"] = commit_tree(o["E3"], o["M"], message="train: #11 #12 #13")
    o["L1"] = commit_tree(o["E1"], o["M"], message="squash #11")
    o["H2"] = update_merge(o["A2"], o["L1"])
    o["L2"] = commit_tree(o["E2"], o["L1"], message="squash #12")
    o["H3"] = update_merge(o["A3"], o["L2"])
    assert tree_of(o["A1"]) == o["E1"]
    assert tree_of(o["H2"]) == o["E2"]
    assert tree_of(o["H3"]) == o["E3"]
    # GitHub's update merge with its parents the other way round.
    o["H2swap"] = update_merge(o["L1"], o["A2"])
    assert tree_of(o["H2swap"]) == o["E2"]
    # One empty commit on top of H2: carried by rule (A), not the head the manifest names.
    o["H2alt"] = commit_tree(o["E2"], o["H2"], message="empty marker")
    # A hand-made update merge whose second parent is not on main.
    o["side"] = commit_tree(tree_of(o["B"]), o["B"], message="off main")
    o["H2x"] = update_merge(o["A2"], o["side"])
    # A train head of another tree, and foreign main commits.
    o["HTbad"] = commit_tree(o["E2"], o["M"], message="train head with another tree")
    o["foreignM"] = commit_tree(tree_of(o["M"]), o["M"], message="foreign merge, same tree")
    o["foreignL1"] = commit_tree(o["E1"], o["L1"], message="foreign merge, same tree")
    run_git("remote", "add", "origin", str(origin), cwd=work)
    for name, oid in o.items():
        if not name.startswith("E"):
            run_git("push", "-q", "origin", "%s:refs/keep/%s" % (oid, name), cwd=work)
    run_git("push", "-q", "origin", "%s:refs/heads/main" % o["M"], cwd=work)
    return {"origin": origin, "oids": o}


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    return build_template(Path(os.path.realpath(tmp_path_factory.mktemp("train-template"))))


def run_entry(run_id, sha, workflow, created=AFTER, status="completed", conclusion="success"):
    return {"id": run_id, "head_sha": sha, "path": workflow[0], "name": workflow[1],
            "created_at": created, "status": status, "conclusion": conclusion}


class World:
    """One test's copy of the train: scripts, receipt store, bare repository, stubs and manifest."""

    def __init__(self, tmp: Path, template: dict):
        self.dir = Path(os.path.realpath(tmp))
        self.scripts = receipt_rig.make(self.dir, SCRIPT.parent)
        receipt_rig.env(self.dir)
        self.store = self.dir / "receipts"
        self.store.mkdir()
        os.chmod(self.store, 0o755)
        (self.store / "review-run.index").write_text("")
        self.origin = self.dir / "origin.git"
        shutil.copytree(template["origin"], self.origin, symlinks=True)
        self.o = dict(template["oids"])
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        for name, text in (("gh", GH_STUB), ("git", GIT_STUB), ("ps", PS_STUB)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.tmp = self.dir / "tmp"
        self.tmp.mkdir()
        self.trains = self.dir / "trains"
        self.manifest_path = self.trains / TRAIN_ID / "train.json"
        self.log = self.dir / "trains.log"
        self.lock_open = True
        o = self.o
        self.world = {
            "prs": {
                "11": {"head": o["A1"], "base_oid": o["M"], "files": [[FILES[11], None]],
                       "branch": "roll/one", "labels": []},
                "12": {"head": o["H2"], "base_oid": o["L1"], "files": [[FILES[12], None]],
                       "branch": "roll/two", "labels": []},
                "13": {"head": o["H3"], "base_oid": o["L2"], "files": [[FILES[13], None]],
                       "branch": "roll/three", "labels": []},
                str(TRAIN_PR): {"head": o["HT"], "base_oid": o["M"],
                                "files": [[path, None] for path in sorted(FILES.values())],
                                "branch": "train/%s" % TRAIN_ID, "labels": ["train"]},
            },
            "runs": {
                o["HT"]: [run_entry(501, o["HT"], CI), run_entry(502, o["HT"], SKILLS),
                          run_entry(503, o["HT"], LINT)],
                o["A1"]: [run_entry(111, o["A1"], LINT)],
                o["A2"]: [run_entry(121, o["A2"], CI), run_entry(122, o["A2"], SKILLS),
                          run_entry(123, o["A2"], LINT)],
                o["A3"]: [run_entry(131, o["A3"], LINT)],
            },
            "jobs": {"502": SKILLS_JOBS, "122": SKILLS_JOBS},
        }
        self.manifest = {
            "version": 1,
            "id": TRAIN_ID,
            "repo": "example/repo",
            "base": "main",
            "main": o["M"],
            "branch": "train/%s" % TRAIN_ID,
            "head": o["HT"],
            "final_tree": o["E3"],
            "union": sorted(FILES.values()),
            "union_sha256": digest(FILES.values()),
            "members": [
                {"pr": number, "url": self.url(number), "head": o["A%d" % position],
                 "files": [FILES[number]], "files_sha256": digest([FILES[number]]),
                 "patch_id": "0" * 40, "expected_tree": o["E%d" % position]}
                for position, number in enumerate((11, 12, 13), 1)
            ],
            "state": "formed",
            "formed_at": "2026-10-25T09:00:00Z",
            "train_pr": TRAIN_PR,
            "train_url": self.url(TRAIN_PR),
        }
        for number in (11, 12, 13):
            self.receipts(number)
        # Every record carries its stores: here each member's is the home
        # store, bound by a train head whose trailers name this test's store.
        # The template's head, with no store trailer, stays as HTbare.
        self.manifest["receipts"] = str(self.store)
        for member in self.manifest["members"]:
            member["receipts"] = str(self.store)
        self.o["HTbare"] = self.o["HT"]
        self.train_head({number: self.store for number in (11, 12, 13)})

    # Fixture writers.

    @staticmethod
    def url(number: int) -> str:
        return "https://github.com/example/repo/pull/%d" % number

    def receipts(self, number, families=("claude-empirical", "sol"), store=None, **change):
        store = store or self.store
        head = self.o["A%d" % (number - 10)] if number in (11, 12, 13) else change.pop("head")
        path = change.pop("path", None) or FILES.get(number)
        tier = TIERS.get(number, "docs")
        model, effort, thinking = WORDS[tier]
        for lane in families:
            claude = lane == "claude-empirical"
            doc = {
                "lane": lane, "served_model": model if claude else SOL, "pr": number,
                "pr_repo": "example/repo", "reviewed_head": head, "round": 2,
                "round_order": "enforced", "verdict": "approved",
                "open_bugs": 0, "result_path": "/dev/null", "tier": tier, "class_claimed": tier,
                "class_from_diff": tier, "class_culprits": [], "changed_files_sha256": digest([path]),
                "requested_model": model if claude else SOL_PIN,
                "requested_effort": effort if claude else None,
                "requested_thinking": None if claude else thinking,
            }
            doc.update(change)
            target = store / ("pr-%d-%s-r%d" % (number, lane, doc["round"])) / "review-run.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps(doc).encode("utf-8")
            target.write_bytes(data)
            fields = [hashlib.sha256(data).hexdigest(), target.relative_to(store).as_posix(),
                      *(str(doc.get(key, "-")) for key in ("reviewed_head", "lane", "round", "pr",
                                                            "reviewed_patch_sha256"))]
            with (store / "review-run.index").open("a") as handle:
                handle.write("\t".join(fields) + "\n")

    def clear_receipts(self, number, store=None):
        store = store or self.store
        index = store / "review-run.index"
        kept = [line for line in index.read_text().splitlines(keepends=True)
                if not line.split("\t")[1].startswith("pr-%d-" % number)]
        index.write_text("".join(kept))
        for directory in store.glob("pr-%d-*" % number):
            shutil.rmtree(directory)

    def new_store(self, name):
        """Another seat's receipt store, `<dir>/<name>/receipts`."""
        store = self.dir / name / "receipts"
        store.mkdir(parents=True)
        os.chmod(store, 0o755)
        (store / "review-run.index").write_text("")
        return store

    def train_head(self, stores, trailer=True, home_lines=None):
        """A train head (tree E3, one parent M) whose trailers name `stores`, each member's recorded
        approval and the home store (or `home_lines` in its place); the pull request's head and HT."""
        o = self.o
        lines = ["Train-Members: " + " ".join("%s %s" % (self.url(n), o["A%d" % (n - 10)]) for n in (11, 12, 13))]
        if trailer:
            lines.append("Train-Stores: " + " ".join(
                "#%d=%s:%s" % (n, store_digest(stores[n]), self.member(n).get("approved_head", self.member(n)["head"]))
                for n in (11, 12, 13)))
            lines.extend(["Train-Home-Store: %s" % store_digest(self.store)] if home_lines is None else home_lines)
        head = run_git("--git-dir", str(self.origin), "commit-tree", o["E3"], "-p", o["M"],
                       "-m", "train: #11 #12 #13", "-m", "\n".join(lines))
        run_git("--git-dir", str(self.origin), "update-ref", "refs/keep/train-stores", head)
        self.world["prs"][str(TRAIN_PR)]["head"] = head
        self.manifest["head"] = head
        self.world["runs"][head] = [run_entry(501, head, CI), run_entry(502, head, SKILLS),
                                    run_entry(503, head, LINT)]
        self.o["HT"] = head
        return head

    def two_stores(self, number=12, families=("claude-empirical", "sol")):
        """Member `number` reviewed in another seat's store B, the others in the home store: B."""
        other = self.new_store("seat-b")
        self.clear_receipts(number)
        self.receipts(number, families=families, store=other)
        stores = {n: (other if n == number else self.store) for n in (11, 12, 13)}
        self.manifest["receipts"] = str(self.store)
        for member in self.manifest["members"]:
            member["receipts"] = str(stores[member["pr"]])
        self.train_head(stores)
        return other

    def set_main(self, name_or_oid):
        oid = self.o.get(name_or_oid, name_or_oid)
        run_git("--git-dir", str(self.origin), "update-ref", "refs/heads/main", oid)

    def main_tip(self) -> str:
        return run_git("--git-dir", str(self.origin), "rev-parse", "refs/heads/main")

    def tree(self, oid) -> str:
        return run_git("--git-dir", str(self.origin), "rev-parse", "%s^{tree}" % oid)

    def member(self, number) -> dict:
        return next(m for m in self.manifest["members"] if m["pr"] == number)

    def second(self):
        """Member 1 has landed as L1; member 2 is updated to H2."""
        self.set_main("L1")
        self.member(11)["landed"] = self.o["L1"]
        self.member(12)["update_head"] = self.o["H2"]
        self.manifest["state"] = "landing"

    def third(self):
        """Members 1 and 2 have landed; member 3 is updated to H3."""
        self.second()
        self.set_main("L2")
        self.member(12)["landed"] = self.o["L2"]
        self.member(13)["update_head"] = self.o["H3"]

    def write_manifest(self):
        directory = self.manifest_path.parent
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(self.trains, 0o700)
        os.chmod(directory, 0o700)
        data = json.dumps(self.manifest, indent=2, sort_keys=True) + "\n"
        if not self.manifest_path.exists() or self.manifest_path.read_text() != data:
            if self.manifest_path.exists():
                self.manifest_path.unlink()
            handle = os.open(self.manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(handle, "w") as stream:
                stream.write(data)
        lock = self.trains / "open.json"
        if self.lock_open and not lock.exists():
            lock.write_text(json.dumps({"id": TRAIN_ID, "manifest": str(self.manifest_path)}) + "\n")
            os.chmod(lock, 0o600)

    def saved(self) -> dict:
        return json.loads(self.manifest_path.read_text())

    def environ(self, **extra) -> dict:
        return receipt_rig.env(
            self.dir,
            PATH="%s:%s" % (self.bin, os.environ["PATH"]),
            MERGE_TEST_DIR=self.dir,
            MERGE_TEST_REPOSITORY=self.origin,
            MERGE_TEST_REAL_GIT=shutil.which("git"),
            TMPDIR=self.tmp,
            **extra,
        )

    def prepare(self):
        (self.dir / "world.json").write_text(json.dumps(self.world))
        self.write_manifest()

    # Commands.

    def reader(self, *args, stdin=b""):
        self.prepare()
        return self.invoke(*args, stdin=stdin)

    def invoke(self, *args, stdin=b""):
        """Run against existing files; never republish a fixture over another writer."""
        return subprocess.run(
            [sys.executable, "-I", str(self.scripts / "review_receipts.py"), *args],
            env=self.environ(), input=stdin, capture_output=True, cwd=self.dir,
            timeout=30,
        )

    def state_bytes(self, number) -> bytes:
        self.prepare()
        pr = self.world["prs"][str(number)]
        return json.dumps({"data": {"repository": {"defaultBranchRef": {"name": "main"}, "pullRequest": {
            "headRefOid": pr["head"], "baseRefName": "main", "baseRefOid": pr["base_oid"],
            "state": "OPEN", "isDraft": False, "body": "ok", "changedFiles": len(pr["files"]),
        }}}}).encode("utf-8")

    def verb(self, command, number, receipts=None, extra=()):
        """`train-landed` or `train-unconfirmed` for member `number` at its head, or `train-landing`.

        The manifest the verb wrote is kept, so a later call does not write the old one back.
        """
        argv = [command, self.world["prs"][str(number)]["head"], str(receipts or self.store), str(number),
                "--manifest", str(self.manifest_path)]
        if command != "train-landing":
            argv += ["--owner", "example", "--repo", "repo"]
        result = self.reader(*argv, *extra)
        self.manifest = self.saved()
        return result

    def landing(self, number, receipts=None):
        """Member `number`'s train check and `train-landing`, then the stub GitHub's merge of its head."""
        check = stored_train_check(self, number, receipts or self.store)
        assert check.returncode == 0, (check.stdout, check.stderr)
        started = self.verb("train-landing", number, receipts)
        assert started.returncode == 0, (started.stdout, started.stderr)
        return subprocess.run(
            [str(self.bin / "gh"), "pr", "merge", self.url(number), "--squash", "--match-head-commit",
             self.world["prs"][str(number)]["head"]],
            env=self.environ(), capture_output=True, cwd=self.dir,
        )

    def calls(self) -> list:
        log = self.dir / "gh.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def world(tmp_path, template):
    return World(tmp_path, template)


def landed_line(world, number, position, head, tip, tree):
    return "merge-pr: train #%d member %d/3 %s head=%s landed=%s tree=%s" % (
        TRAIN_PR, position, world.url(number), head, tip, tree)


def check_refused(result, reason):
    """A reader verb refused: exit 2, its one line starting with `reason`."""
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert result.stdout.decode().startswith(reason), result.stdout


def check_certified(world, result, number, position):
    """The reader's `train` check passed for member `number`."""
    assert result.returncode == 0, (result.stdout, result.stderr)
    member = world.member(number)
    assert result.stdout.decode() == "ok train train_pr=%d member=%d/3 reviewed=%s head=%s tree=%s\n" % (
        TRAIN_PR, position, member["head"], world.world["prs"][str(number)]["head"], member["expected_tree"])


def identity(world, number):
    """The reader's `identity` verb on the stub GitHub's answer for pull request `number`."""
    world.prepare()
    answer = subprocess.run(
        [str(world.bin / "gh"), "api", "graphql", "query=headRefName labels", "number=%d" % number],
        env=world.environ(), capture_output=True, cwd=world.dir, check=True,
    ).stdout
    return world.reader("identity", stdin=answer)


def unrelated_train(world, number):
    """The reader's `unrelated --train` carry proof for member `number`."""
    files = world.tmp / "files.jsonl"
    files.write_text(json.dumps([FILES[number], None]) + "\n")
    return world.reader("unrelated", world.world["prs"][str(number)]["head"], str(world.store), str(number),
                        "--files", str(files), "--owner", "example", "--repo", "repo",
                        "--train", str(world.manifest_path), stdin=world.state_bytes(number))


# M: landing.

def test_m1_first_member_lands_and_is_recorded(world):
    o = world.o
    world.landing(11)
    result = world.verb("train-landed", 11)
    tip = world.main_tip()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.decode() == "ok landed=%s tree=%s\n" % (tip, o["E1"])
    saved = world.saved()
    assert saved["state"] == "landing"
    assert saved["members"][0]["landed"] == tip
    assert "landed" not in saved["members"][1]
    assert world.log.read_text().splitlines() == [landed_line(world, 11, 1, o["A1"], tip, o["E1"])]
    assert stat.S_IMODE(os.stat(world.manifest_path).st_mode) == 0o600
    assert os.stat(world.manifest_path).st_nlink == 1


def test_m2_second_member_lands_through_the_carry(world):
    o = world.o
    world.second()
    # A main run still in progress on the landed prefix never refuses (fail closed on observed failure).
    world.world["runs"][o["L1"]] = [run_entry(901, o["L1"], CI, status="in_progress", conclusion=None)]
    carried = unrelated_train(world, 12)
    assert carried.returncode == 0, (carried.stdout, carried.stderr)
    assert " approved=%s " % o["A2"] in carried.stdout.decode()
    assert " conditions=a,b,c,d,train " in carried.stdout.decode()
    world.landing(12)
    result = world.verb("train-landed", 12)
    assert result.returncode == 0, (result.stdout, result.stderr)
    tip = world.main_tip()
    saved = world.saved()
    assert saved["members"][1]["landed"] == tip
    assert world.tree(tip) == o["E2"]
    assert world.log.read_text().splitlines() == [landed_line(world, 12, 2, o["H2"], tip, o["E2"])]


def test_m3_a_pull_request_the_manifest_does_not_name_refuses(world):
    # #99 has member 1's very head and its own receipts: only its number is foreign.
    o = world.o
    world.world["prs"]["99"] = dict(world.world["prs"]["11"], branch="roll/other")
    world.receipts(99, head=o["A1"], path=FILES[11])
    result = stored_train_check(world, 99, world.store, approved=o["A1"])
    check_refused(result, "train_manifest_member_missing: #99 is not a member of train %s" % TRAIN_ID)


def test_m4_a_head_other_than_the_manifests_refuses(world):
    o = world.o
    world.second()
    world.world["prs"]["12"]["head"] = o["H2alt"]
    result = stored_train_check(world, 12, world.store)
    check_refused(result, "train_manifest_head_mismatch: #12 given=%s expected=%s" % (o["H2alt"], o["H2"]))


def test_m5_a_halted_train_lands_nothing(world):
    world.manifest["state"] = "halted"
    world.manifest["halt_reason"] = "train_landed_tree_mismatch member=1 landed_tree=x expected=y"
    result = stored_train_check(world, 11, world.store)
    check_refused(result, "train_halted: train_landed_tree_mismatch member=1 landed_tree=x expected=y")


def test_m6_a_member_before_its_turn_refuses(world):
    o = world.o
    world.world["prs"]["12"].update(head=o["A2"], base_oid=o["B"])
    result = stored_train_check(world, 12, world.store)
    check_refused(result, "train_member_order: #12 lands after #11, which has not landed")


def test_m7_main_moved_before_the_first_member_refuses(world):
    world.set_main("foreignM")
    result = stored_train_check(world, 11, world.store)
    check_refused(result, "train_main_moved: main is at %s, expected %s" % (world.o["foreignM"], world.o["M"]))


def test_m8_main_moved_after_a_landing_refuses(world):
    world.second()
    world.set_main("foreignL1")
    result = stored_train_check(world, 12, world.store)
    check_refused(result, "train_main_moved: main is at %s, expected %s" % (world.o["foreignL1"], world.o["L1"]))


def test_m9_a_red_run_on_the_landed_prefix_refuses(world):
    o = world.o
    world.second()
    world.world["runs"][o["L1"]] = [run_entry(901, o["L1"], CI, conclusion="failure")]
    world.world["jobs"]["901"] = [{"name": "test", "conclusion": "failure", "steps": []}]
    result = stored_train_check(world, 12, world.store)
    check_refused(result, "train_prefix_run_red: member=1 run=901 job=test")


def test_m10_a_head_whose_tree_is_not_the_predicted_tree_refuses(world):
    o = world.o
    world.second()
    world.member(12)["expected_tree"] = o["E3"]
    result = stored_train_check(world, 12, world.store)
    check_refused(result, "train_member_tree_mismatch: #12 tree=%s expected=%s" % (o["E2"], o["E3"]))


def test_m11_an_update_merge_with_its_parents_swapped_refuses(world):
    # Condition (d) refuses this head first on the merge path (A2 is off its
    # first-parent chain), so the reader's own L4 predicate is run directly.
    o = world.o
    world.second()
    world.world["prs"]["12"]["head"] = o["H2swap"]
    world.member(12)["update_head"] = o["H2swap"]
    result = world.reader("train", o["H2swap"], str(world.store), "12", "--manifest", str(world.manifest_path),
                          "--owner", "example", "--repo", "repo", "--approved", o["A2"],
                          stdin=world.state_bytes(12))
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout.decode().strip() == "train_update_shape: #12 parents=%s,%s expected=%s,%s" % (
        o["L1"], o["A2"], o["A2"], o["L1"])


def test_m12_a_closed_train_pull_request_refuses(world):
    world.world["prs"][str(TRAIN_PR)]["state"] = "CLOSED"
    check_refused(stored_train_check(world, 11, world.store), "train_pr_not_open: #50 state=CLOSED")


def test_m13_a_train_pull_request_back_in_draft_refuses(world):
    world.world["prs"][str(TRAIN_PR)]["draft"] = True
    check_refused(stored_train_check(world, 11, world.store), "train_pr_draft: #50")


def test_m14_a_train_head_of_another_tree_refuses(world):
    # The manifest names the very head the pull request has; only its tree is wrong.
    o = world.o
    world.world["prs"][str(TRAIN_PR)]["head"] = o["HTbad"]
    world.manifest["head"] = o["HTbad"]
    check_refused(stored_train_check(world, 11, world.store),
                  "train_head_tree_mismatch: #50 head=%s tree=%s expected=%s" % (o["HTbad"], o["E2"], o["E3"]))


def test_m14_a_marker_commit_with_the_final_tree_still_certifies(world):
    # A commit on the train head with the final tree certifies whatever its
    # sha. The stores bind through the head commit's trailers, so the marker
    # repeats the train head's message.
    o = world.o
    message = run_git("--git-dir", str(world.origin), "cat-file", "commit", o["HT"]).split("\n\n", 1)[1]
    marker = run_git("--git-dir", str(world.origin), "commit-tree", o["E3"], "-p", o["HT"],
                     "-m", "READY marker", "-m", message)
    run_git("--git-dir", str(world.origin), "update-ref", "refs/keep/marker", marker)
    world.world["prs"][str(TRAIN_PR)]["head"] = marker
    world.world["runs"][marker] = [
        run_entry(601, marker, CI), run_entry(602, marker, SKILLS), run_entry(603, marker, LINT)
    ]
    world.world["jobs"]["602"] = SKILLS_JOBS
    check_certified(world, stored_train_check(world, 11, world.store), 11, 1)


def test_m15_train_runs_before_ready_refuse(world):
    o = world.o
    for run in world.world["runs"][o["HT"]]:
        run["created_at"] = BEFORE
    check_refused(stored_train_check(world, 11, world.store),
                  "train_ci_refused: e no workflow run on %s was created after READY" % o["HT"])


def test_m16_a_failed_job_in_a_green_train_run_refuses(world):
    world.world["jobs"]["501"] = [{"name": "test", "conclusion": "failure", "steps": []}]
    check_refused(stored_train_check(world, 11, world.store),
                  "train_ci_refused: e workflow run 501 job test conclusion='failure'")


def test_m17_a_failed_admission_step_on_the_train_run_refuses(world):
    world.world["jobs"]["502"] = [
        {"name": "skills lints", "conclusion": "success",
         "steps": [{"name": ADMISSION_STEP, "conclusion": "failure"}]},
        {"name": "test", "conclusion": "success", "steps": []},
    ]
    check_refused(stored_train_check(world, 11, world.store),
                  "train_ci_refused: e workflow run 502 job skills lints step %r conclusion='failure'" % ADMISSION_STEP)


def test_m18_a_workflow_the_union_selects_without_a_train_run_refuses(world):
    o = world.o
    world.world["runs"][o["HT"]] = [run_entry(503, o["HT"], LINT)]
    check_refused(stored_train_check(world, 11, world.store),
                  "train_ci_refused: e workflow CI has no run on %s after READY" % o["HT"])


def test_m19_a_red_run_on_the_members_reviewed_head_refuses(world):
    o = world.o
    world.second()
    world.world["runs"][o["A2"]][0]["conclusion"] = "failure"
    check_refused(stored_train_check(world, 12, world.store),
                  "train_member_ci_refused: e workflow run 121 status='completed' conclusion='failure'")


def test_m20_no_run_on_the_members_reviewed_head_refuses(world):
    o = world.o
    world.second()
    world.world["runs"][o["A2"]] = []
    check_refused(stored_train_check(world, 12, world.store),
                  "train_member_ci_refused: e no workflow run on %s was created after READY" % o["A2"])


def test_m21_a_workflow_the_members_paths_select_without_a_run_refuses(world):
    o = world.o
    world.second()
    world.world["runs"][o["A2"]] = [run_entry(121, o["A2"], CI), run_entry(123, o["A2"], LINT)]
    check_refused(stored_train_check(world, 12, world.store),
                  "train_member_ci_refused: e workflow Skills CI has no run on %s after READY" % o["A2"])


def test_m22_a_failed_run_on_the_update_head_refuses(world):
    o = world.o
    world.second()
    world.world["runs"][o["H2"]] = [run_entry(701, o["H2"], CI, conclusion="failure")]
    world.world["jobs"]["701"] = [{"name": "test", "conclusion": "failure", "steps": []}]
    check_refused(stored_train_check(world, 12, world.store), "train_member_update_run_red: run=701 job=test")


# The main tree proof: a ci.yml push run on main that skipped a job is
# certified only by a valid marker (scripts/ci/main_tree_proof.py); an
# unproven skip refuses by its own name, never as red.
MARKER_STEP = "Main tree proof: head %s run 7" % ("6" * 40)


def push_run(run_id, sha, workflow=CI):
    return dict(run_entry(run_id, sha, workflow), event="push", head_branch="main")


def skip_jobs(marker=None):
    jobs = [{"name": "test", "conclusion": "skipped", "steps": []}]
    if marker is not None:
        jobs.append({"name": "main tree proof", "conclusion": "success",
                     "steps": [{"name": MARKER_STEP, "conclusion": marker}]})
    return jobs


@pytest.mark.parametrize("marker", [None, "skipped", "failure"], ids=["no-proof", "marker-skipped", "marker-failed"])
def test_m9_an_unproven_skip_on_the_landed_prefix_refuses(world, marker):
    o = world.o
    world.second()
    world.world["runs"][o["L1"]] = [push_run(901, o["L1"])]
    world.world["jobs"]["901"] = skip_jobs(marker)
    check_refused(stored_train_check(world, 12, world.store),
                  "train_prefix_run_skip_unproven: member=1 run=901 job=test")


@pytest.mark.parametrize("run", ["proven", "pull-request", "other-workflow"])
def test_m9_a_proven_or_unread_skip_on_the_landed_prefix_merges(world, run):
    o = world.o
    world.second()
    world.world["runs"][o["L1"]] = [
        push_run(901, o["L1"]) if run == "proven" else
        run_entry(901, o["L1"], CI) if run == "pull-request" else push_run(901, o["L1"], SKILLS)]
    world.world["jobs"]["901"] = skip_jobs("success" if run == "proven" else None)
    check_certified(world, stored_train_check(world, 12, world.store), 12, 2)


def test_m22_an_unproven_skip_on_an_update_head_push_run_refuses(world):
    o = world.o
    world.second()
    world.world["runs"][o["H2"]] = [push_run(701, o["H2"])]
    world.world["jobs"]["701"] = skip_jobs()
    check_refused(stored_train_check(world, 12, world.store),
                  "train_member_update_run_skip_unproven: run=701 job=test")


def test_m22_a_skipped_job_on_an_update_head_pull_request_run_is_not_red(world):
    o = world.o
    world.second()
    world.world["runs"][o["H2"]] = [run_entry(701, o["H2"], CI)]
    world.world["jobs"]["701"] = skip_jobs()
    check_certified(world, stored_train_check(world, 12, world.store), 12, 2)


def test_m23_cancelled_and_unfinished_update_runs_are_ignored(world):
    o = world.o
    world.second()
    world.world["runs"][o["H2"]] = [
        run_entry(701, o["H2"], CI, conclusion="cancelled"),
        run_entry(702, o["H2"], SKILLS, status="in_progress", conclusion=None),
    ]
    world.world["jobs"]["701"] = [{"name": "test", "conclusion": "cancelled", "steps": []}]
    check_certified(world, stored_train_check(world, 12, world.store), 12, 2)


def test_m24_unknown_mergeability_refuses_and_lands_nothing(world):
    world.world["prs"]["11"]["mergeable"] = "UNKNOWN"
    result = stored_train_check(world, 11, world.store)
    check_refused(result, "train_member_mergeability_unknown: #11")
    assert world.saved()["state"] == "formed"


def test_m26_the_landed_tree_is_read_back_and_recorded(world):
    o = world.o
    world.landing(11)
    result = world.verb("train-landed", 11)
    assert result.returncode == 0, (result.stdout, result.stderr)
    tip = world.main_tip()
    assert tip != o["M"]
    assert world.tree(tip) == o["E1"]
    assert world.saved()["members"][0]["landed"] == tip
    assert len(world.log.read_text().splitlines()) == 1


def test_m27_a_landed_tree_that_is_not_the_members_halts_the_train(world):
    o = world.o
    world.world["squash_tree"] = {"11": o["E3"]}
    world.landing(11)
    result = world.verb("train-landed", 11)
    reason = "train_landed_tree_mismatch member=1 landed_tree=%s expected=%s" % (o["E3"], o["E1"])
    halted(result, world, 11, 1, o["A1"], reason)
    assert (world.dir / "merged-11").exists()


def test_m28_an_unwritable_trains_log_halts_the_train(world):
    world.log.write_text("")
    os.chmod(world.log, 0o400)
    try:
        world.landing(11)
        result = world.verb("train-landed", 11)
    finally:
        os.chmod(world.log, 0o600)
    assert result.returncode == TRAIN_HALTED, (result.stdout, result.stderr)
    assert result.stdout.decode().startswith("train_log_unwritable: %s" % world.log), result.stdout
    assert (world.dir / "merged-11").exists()
    saved = world.saved()
    assert saved["state"] == "halted"
    assert saved["halt_reason"].startswith("train_log_unwritable: ")


def test_m29_the_train_pull_request_never_merges_by_its_branch(world):
    # Its label removed, the train's own branch still marks it.
    world.world["prs"][str(TRAIN_PR)]["labels"] = []
    check_refused(identity(world, TRAIN_PR), "train_pr_never_merges: head branch train/%s" % TRAIN_ID)


def test_m29_the_train_branch_prefix_is_matched_in_any_case(world):
    world.world["prs"][str(TRAIN_PR)]["labels"] = []
    world.world["prs"][str(TRAIN_PR)]["branch"] = "Train/%s" % TRAIN_ID
    check_refused(identity(world, TRAIN_PR), "train_pr_never_merges: head branch Train/%s" % TRAIN_ID)


def test_m29_the_train_pull_request_never_merges_by_its_label(world):
    world.world["prs"][str(TRAIN_PR)]["branch"] = "roll/renamed"
    check_refused(identity(world, TRAIN_PR), "train_pr_never_merges: label train")


def test_m30_the_train_pull_request_never_merges_with_train_either(world):
    check_refused(identity(world, TRAIN_PR), "train_pr_never_merges: head branch train/%s" % TRAIN_ID)
    check_refused(stored_train_check(world, TRAIN_PR, world.store, approved=world.o["HT"]),
                  "train_pr_never_merges: #50 is train %s's own pull request" % TRAIN_ID)


def test_m32_carry_condition_d_still_refuses_under_train(world):
    o = world.o
    world.second()
    world.world["prs"]["12"]["head"] = o["H2x"]
    world.member(12)["update_head"] = o["H2x"]
    result = unrelated_train(world, 12)
    check_refused(result, "unrelated_update_refused: d %s second parent %s is not an ancestor of base %s"
                  % (o["H2x"], o["side"], o["L1"]))


def test_m34_a_single_family_docs_member_rides_in_the_home_store(world):
    world.clear_receipts(11)
    world.receipts(11, families=("claude-empirical",))
    result = stored_train_check(world, 11, world.store, extra=["--single-family-docs"])
    check_certified(world, result, 11, 1)


def halt_line(world, number, position, head, reason):
    return "merge-pr: train #%d halted at member %d/3 %s head=%s reason=%s" % (
        TRAIN_PR, position, world.url(number), head, reason)


def halted(result, world, number, position, head, reason):
    """The verb exits TRAIN_HALTED, the manifest is halted with `reason`, and trains.log has its one line."""
    assert result.returncode == TRAIN_HALTED, (result.returncode, result.stdout, result.stderr)
    assert result.stdout.decode() == reason + "\n"
    saved = world.saved()
    assert saved["state"] == "halted"
    assert saved["halt_reason"] == reason
    assert "landed" not in saved["members"][position - 1]
    assert world.log.read_text().splitlines() == [halt_line(world, number, position, head, reason)]


def test_m35_a_refused_merge_call_lands_nothing_and_halts_the_train(world):
    o = world.o
    world.second()
    world.world["merge_status"] = 1
    assert world.landing(12).returncode == 1
    result = world.verb("train-unconfirmed", 12, extra=["--stage", "train_merge_call_failed"])
    halted(result, world, 12, 2, o["H2"], "train_merge_call_failed member=2 pr=#12: pr_not_merged: state=OPEN")
    assert world.main_tip() == o["L1"]
    assert world.saved()["members"][0]["landed"] == o["L1"]


# After the merge call, MERGED unconfirmed: the train reconciles or halts, never stays landing.

def test_m37_a_failed_confirmation_read_after_a_real_merge_halts_the_train(world):
    o = world.o
    world.world["state_status_after_merge"] = 1
    world.landing(11)
    result = world.verb("train-unconfirmed", 11, extra=["--stage", "train_merge_unconfirmed"])
    reason = "train_merge_unconfirmed member=1 pr=#11: pr_state_unreadable: gh api graphql failed or did not parse"
    halted(result, world, 11, 1, o["A1"], reason)
    assert (world.dir / "merged-11").exists()
    assert world.tree(world.main_tip()) == o["E1"]
    # The halted train lands nothing more until train-pr.sh abort releases it.
    landing = world.reader("train-landing", o["A1"], str(world.store), "11", "--manifest", str(world.manifest_path))
    assert landing.returncode == 2
    assert landing.stdout.decode().strip() == "train_halted: %s" % reason


def test_m38_a_merge_call_that_fails_after_a_real_merge_halts_when_github_lags(world):
    o = world.o
    world.world["merge_status_after"] = 1
    world.world["prs"]["11"]["state"] = "OPEN"
    assert world.landing(11).returncode == 1
    result = world.verb("train-unconfirmed", 11, extra=["--stage", "train_merge_call_failed"])
    halted(result, world, 11, 1, o["A1"], "train_merge_call_failed member=1 pr=#11: pr_not_merged: state=OPEN")
    assert (world.dir / "merged-11").exists()


def test_m39_a_merge_that_does_not_read_merged_halts_the_train(world):
    o = world.o
    world.world["prs"]["11"]["state"] = "OPEN"
    world.landing(11)
    result = world.verb("train-unconfirmed", 11, extra=["--stage", "train_merge_not_merged"])
    halted(result, world, 11, 1, o["A1"], "train_merge_not_merged member=1 pr=#11: pr_not_merged: state=OPEN")


@pytest.mark.parametrize("stage", ["train_merge_unconfirmed", "train_merge_call_failed"])
def test_m40_a_merge_github_reads_back_is_reconciled_through_l8(world, stage):
    o = world.o
    world.landing(11)
    result = world.verb("train-unconfirmed", 11, extra=["--stage", stage])
    assert result.returncode == 0, (result.stdout, result.stderr)
    tip = world.main_tip()
    assert result.stdout.decode() == "ok landed=%s tree=%s\n" % (tip, o["E1"])
    saved = world.saved()
    assert saved["state"] == "landing"
    assert "halt_reason" not in saved
    assert saved["members"][0]["landed"] == tip
    assert world.log.read_text().splitlines() == [landed_line(world, 11, 1, o["A1"], tip, o["E1"])]


def test_m41_a_reconcile_needs_the_tip_the_member_landed_on_as_its_parent(world):
    o = world.o
    # The predicted tree, but on a commit main never had before the merge.
    world.world["squash_parent"] = o["foreignM"]
    world.landing(11)
    result = world.verb("train-unconfirmed", 11, extra=["--stage", "train_merge_unconfirmed"])
    halted(result, world, 11, 1, o["A1"],
           "train_merge_unconfirmed member=1 pr=#11: landed_parents=%s expected=%s" % (o["foreignM"], o["M"]))


def test_m42_a_reconcile_needs_the_predicted_tree(world):
    o = world.o
    world.world["squash_tree"] = {"11": o["E3"]}
    world.landing(11)
    result = world.verb("train-unconfirmed", 11, extra=["--stage", "train_merge_unconfirmed"])
    halted(result, world, 11, 1, o["A1"],
           "train_merge_unconfirmed member=1 pr=#11: landed_tree=%s expected=%s" % (o["E3"], o["E1"]))


def test_m43_a_run_stopped_after_the_merge_call_still_records_the_landing(world):
    o = world.o
    world.landing(11)
    result = world.verb("train-unconfirmed", 11, extra=["--stage", "train_landed_interrupted"])
    assert result.returncode == 0, (result.stdout, result.stderr)
    tip = world.main_tip()
    saved = world.saved()
    assert saved["members"][0]["landed"] == tip
    assert saved["state"] == "landing"
    assert world.log.read_text().splitlines() == [landed_line(world, 11, 1, o["A1"], tip, o["E1"])]


def test_m43_a_run_stopped_after_the_merge_call_halts_when_it_cannot_reconcile(world):
    o = world.o
    world.world["state_status_after_merge"] = 1
    world.landing(11)
    result = world.verb("train-unconfirmed", 11, extra=["--stage", "train_landed_interrupted"])
    reason = "train_landed_interrupted member=1 pr=#11: pr_state_unreadable: gh api graphql failed or did not parse"
    halted(result, world, 11, 1, o["A1"], reason)


def test_m45_l8_needs_the_tip_the_member_landed_on_as_its_parent(world):
    # The predicted tree, but on a commit main never had before the merge.
    o = world.o
    world.world["squash_parent"] = o["foreignM"]
    world.landing(11)
    result = world.verb("train-landed", 11)
    reason = "train_landed_parent_mismatch member=1 landed_parents=%s expected=%s" % (o["foreignM"], o["M"])
    halted(result, world, 11, 1, o["A1"], reason)


@pytest.mark.parametrize("command", ["train-landed", "train-unconfirmed"])
def test_m45_main_moved_to_a_same_tree_commit_before_l8_reads_halts(world, command):
    # By L8's read, main has moved on to a commit with the member's tree whose parent is the
    # member's squash, not the tip it landed on: the train halts and records nothing.
    o = world.o
    world.world["move_main"] = "before_read"
    world.landing(11)
    extra = ["--stage", "train_merge_unconfirmed"] if command == "train-unconfirmed" else []
    result = world.verb(command, 11, extra=extra)
    squash = (world.dir / "merged-11").read_text()
    moved = (world.dir / "main-moved").read_text()
    assert world.main_tip() == moved
    assert world.tree(moved) == world.tree(squash) == o["E1"]
    prefix = ("train_landed_parent_mismatch member=1 " if command == "train-landed"
              else "train_merge_unconfirmed member=1 pr=#11: ")
    halted(result, world, 11, 1, o["A1"], prefix + "landed_parents=%s expected=%s" % (squash, o["M"]))


@pytest.mark.parametrize("command", ["train-landed", "train-unconfirmed"])
def test_m46_the_landing_recorded_is_the_tip_l8_checked(world, command):
    # Main moves on to a same-tree commit right after L8's one read: the record is the tip that
    # was read and checked, never a later one.
    o = world.o
    world.world["move_main"] = "after_read"
    world.landing(11)
    extra = ["--stage", "train_merge_unconfirmed"] if command == "train-unconfirmed" else []
    result = world.verb(command, 11, extra=extra)
    assert result.returncode == 0, (result.stdout, result.stderr)
    squash = (world.dir / "merged-11").read_text()
    moved = (world.dir / "main-moved").read_text()
    assert world.main_tip() == moved != squash
    assert world.tree(moved) == o["E1"]
    saved = world.saved()
    assert saved["state"] == "landing"
    assert saved["members"][0]["landed"] == squash
    assert world.log.read_text().splitlines() == [landed_line(world, 11, 1, o["A1"], squash, o["E1"])]


def test_m36_the_last_member_lands_and_close_stays_a_separate_call(world):
    o = world.o
    world.third()
    world.landing(13)
    result = world.verb("train-landed", 13)
    assert result.returncode == 0, (result.stdout, result.stderr)
    tip = world.main_tip()
    saved = world.saved()
    assert saved["members"][2]["landed"] == tip
    assert world.tree(tip) == o["E3"] == saved["final_tree"]
    assert saved["state"] == "landing"


# X: the condition (e) refactor.

def load_reader(world):
    spec = importlib.util.spec_from_file_location("review_receipts_train_x2", world.scripts / "review_receipts.py")
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def test_x2_both_callers_prove_condition_e_through_one_function(world, monkeypatch):
    o = world.o
    world.second()
    world.prepare()
    for key, value in world.environ().items():
        monkeypatch.setenv(key, str(value))
    for key in receipt_rig.TEMP_VARIABLES:
        if key != "TMPDIR":
            monkeypatch.delenv(key, raising=False)
    tempfile.tempdir = None
    try:
        reader = load_reader(world)
        calls = []

        def recorder(slug, number, sha, required_jobs, expected, *, head_branch=None, ready_window=False):
            calls.append((slug, number, sha, sorted(expected)))
            branches.append((number, head_branch))
            windows.append((number, ready_window))
            reader.refuse("unrelated_update_refused: e sentinel from the shared (e)")

        branches = []
        windows = []

        monkeypatch.setattr(reader, "post_ready_runs_green", recorder)
        files = world.tmp / "files.jsonl"
        files.write_text(json.dumps([FILES[12], None]) + "\n")
        with pytest.raises(reader.Refusal) as unrelated:
            reader.unrelated_update_check(world.state_bytes(12), o["H2"], str(world.store), 12, str(files),
                                          "example", "repo")
        with pytest.raises(reader.Refusal) as train:
            reader.train_check(world.state_bytes(12), o["H2"], str(world.store), 12, str(world.manifest_path),
                               "example", "repo", o["A2"], False)
    finally:
        tempfile.tempdir = None
    assert str(unrelated.value) == "unrelated_update_refused: e sentinel from the shared (e)"
    assert str(train.value) == "train_ci_refused: e sentinel from the shared (e)"
    every = sorted([CI[0], SKILLS[0], LINT[0]])
    assert calls == [("example/repo", 12, o["H2"], every), ("example/repo", TRAIN_PR, o["HT"], every)]
    # The train path stays unbound: L5 passes no head branch.
    assert [branch for number, branch in branches if number == TRAIN_PR] == [None]
    # Condition (e) reads every run on the head (owner decision 2026-11-23);
    # the train's L5 keeps the created-after-READY window.
    assert windows == [(12, False), (TRAIN_PR, True)]


def test_x9_every_caller_selects_the_base_filtered_workflows_for_the_live_base(world, monkeypatch):
    # lint.yml and skills-ci.yml run only on pull requests into main: condition (e),
    # the train certificate (L5) and the member re-read (L6) must each pass the
    # live base, `main`, or the two drop out of the expected set unnoticed.
    o = world.o
    world.second()
    world.prepare()
    for key, value in world.environ().items():
        monkeypatch.setenv(key, str(value))
    for key in receipt_rig.TEMP_VARIABLES:
        if key != "TMPDIR":
            monkeypatch.delenv(key, raising=False)
    tempfile.tempdir = None
    try:
        reader = load_reader(world)
        calls = []

        def recorder(slug, number, sha, required_jobs, expected, *, head_branch=None, ready_window=False):
            calls.append((number, sha, sorted(expected)))
            windows.append((number, ready_window))
            if number != TRAIN_PR:
                reader.refuse("unrelated_update_refused: e sentinel after the expected set")

        windows = []
        monkeypatch.setattr(reader, "post_ready_runs_green", recorder)
        files = world.tmp / "files.jsonl"
        files.write_text(json.dumps([FILES[12], None]) + "\n")
        with pytest.raises(reader.Refusal) as unrelated:
            reader.unrelated_update_check(world.state_bytes(12), o["H2"], str(world.store), 12, str(files),
                                          "example", "repo")
        with pytest.raises(reader.Refusal) as member:
            reader.train_check(world.state_bytes(12), o["H2"], str(world.store), 12, str(world.manifest_path),
                               "example", "repo", o["A2"], False)
    finally:
        tempfile.tempdir = None
    assert str(unrelated.value) == "unrelated_update_refused: e sentinel after the expected set"
    assert str(member.value) == "train_member_ci_refused: e sentinel after the expected set"
    every = sorted([CI[0], SKILLS[0], LINT[0]])
    assert calls == [(12, o["H2"], every), (TRAIN_PR, o["HT"], every), (12, o["A2"], every)]
    # L5 and L6 keep the READY window; condition (e) has none.
    assert windows == [(12, False), (TRAIN_PR, True), (12, True)]


def test_x2_the_train_shows_conditions_e_text_behind_its_prefix(world):
    # The same red job, read by condition (e) for the train head through `train`.
    world.world["jobs"]["503"] = [{"name": "lint", "conclusion": "skipped", "steps": []}]
    result = world.reader("train", world.o["A1"], str(world.store), "11", "--manifest", str(world.manifest_path),
                          "--owner", "example", "--repo", "repo", "--approved", world.o["A1"],
                          stdin=world.state_bytes(11))
    assert result.returncode == 2
    assert result.stdout.decode().strip() == "train_ci_refused: e workflow run 503 job lint conclusion='skipped'"


def workflow_repo(tmp_path, files: dict) -> tuple:
    repo = tmp_path / "workflows"
    run_git("init", "-q", "-b", "main", str(repo))
    for relative, text in files.items():
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        (repo / relative).write_text(text)
    run_git("add", "-A", cwd=repo)
    run_git("commit", "-q", "-m", "workflows", cwd=repo)
    return repo / ".git", run_git("rev-parse", "HEAD", cwd=repo)


UNFILTERED = {
    ".github/workflows/commit-identity.yml": (
        "name: Commit identity\non:\n  pull_request:\n    types: [opened, synchronize, reopened, ready_for_review]\n"
        "jobs: {a: {runs-on: x, steps: [{run: 'true'}]}}\n"
    ),
    ".github/workflows/ledger-leak.yml": (
        "name: ledger data leak\non:\n  push:\n    branches: [main]\n  pull_request:\n"
        "    types: [opened, synchronize, reopened, ready_for_review]\n"
        "jobs: {a: {runs-on: x, steps: [{run: 'true'}]}}\n"
    ),
    ".github/workflows/workflow-triggers.yml": (
        "name: workflow triggers\non:\n  push:\n    branches: [main]\n  pull_request:\n"
        "    types: [opened, synchronize, reopened, ready_for_review]\n"
        "jobs: {a: {runs-on: x, steps: [{run: 'true'}]}}\n"
    ),
}
FILTERED = {
    ".github/workflows/ci.yml": (
        "name: CI\non:\n  push:\n    branches: [main]\n    paths: ['scripts/**']\n  pull_request:\n"
        "    types: [opened, synchronize, reopened, ready_for_review, labeled]\n"
        "    paths:\n      - 'scripts/**'\n      - 'skills/*/SKILL.md'\n      - 'skills/**'\n"
        "jobs: {a: {runs-on: x, steps: [{run: 'true'}]}}\n"
    ),
    ".github/workflows/skills-ci.yml": (
        "name: Skills CI\non:\n  pull_request:\n    types: [opened, synchronize, reopened, ready_for_review]\n"
        "    paths: ['skills/**', 'README.md']\n"
        "jobs: {a: {runs-on: x, steps: [{run: 'true'}]}}\n"
    ),
    ".github/workflows/deploy.yml": (
        "name: deploy\non:\n  push:\n    branches: [main]\njobs: {a: {runs-on: x, steps: [{run: 'true'}]}}\n"
    ),
    ".github/workflows/notes.txt": "not a workflow\n",
}


@pytest.fixture
def reader_module(tmp_path):
    scripts = receipt_rig.make(tmp_path, SCRIPT.parent)
    spec = importlib.util.spec_from_file_location("review_receipts_train_grammar", scripts / "review_receipts.py")
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def test_x4_expected_workflows_reads_github_path_filters(tmp_path, reader_module):
    git_dir, head = workflow_repo(tmp_path, {**UNFILTERED, **FILTERED})
    unfiltered = {path: text.split("\n", 1)[0][len("name: "):] for path, text in UNFILTERED.items()}
    selected = reader_module.expected_workflows(str(git_dir), head, ["skills/x/SKILL.md", "docs/a.md"], "main")
    assert selected == {**unfiltered, ".github/workflows/ci.yml": "CI", ".github/workflows/skills-ci.yml": "Skills CI"}
    assert reader_module.expected_workflows(str(git_dir), head, ["docs/a.md"], "main") == unfiltered
    # `**` spans segments; `*` stays inside one; a push-only workflow never runs on a pull request.
    assert reader_module.expected_workflows(str(git_dir), head, ["skills/x/y/z.py"], "main") == {
        **unfiltered, ".github/workflows/ci.yml": "CI", ".github/workflows/skills-ci.yml": "Skills CI"}
    assert reader_module.expected_workflows(str(git_dir), head, ["README.md"], "main") == {
        **unfiltered, ".github/workflows/skills-ci.yml": "Skills CI"}


@pytest.mark.parametrize(("text", "why"), [
    ("name: CI\non:\n  pull_request:\n    paths: ['scripts/**'\n", "not YAML the reader parses"),
    ("name: CI\non:\n  pull_request:\n    paths-ignore: ['docs/?.md']\njobs: {}\n", "paths-ignore pattern"),
    ("name: CI\non:\n  pull_request:\n    paths: ['a/**']\n    paths-ignore: ['docs/**']\njobs: {}\n",
     "both `paths` and `paths-ignore`"),
    ("name: CI\non:\n  pull_request:\n    paths: ['!docs/**', 'scripts/**']\njobs: {}\n", "outside the shared"),
    ("name: CI\non:\n  pull_request:\n    paths: ['**.md']\njobs: {}\n", "outside the shared"),
    ("name: CI\non:\n  pull_request:\n    paths: 'scripts/**'\njobs: {}\n", "not a non-empty list"),
    ("name: CI\non: 7\njobs: {}\n", "`on` is not an event"),
    ("name: CI\njobs: {}\n", "no single `on` key"),
])
def test_x5_a_workflow_the_reader_cannot_read_exactly_refuses(tmp_path, reader_module, text, why):
    git_dir, head = workflow_repo(tmp_path, {**UNFILTERED, ".github/workflows/ci.yml": text})
    with pytest.raises(reader_module.Refusal) as refusal:
        reader_module.expected_workflows(str(git_dir), head, ["docs/a.md"], "main")
    assert str(refusal.value).startswith("workflow_paths_unreadable: .github/workflows/ci.yml ("), refusal.value
    assert why in str(refusal.value)


def filtered_ci(trigger: str) -> str:
    """A CI workflow whose `on.pull_request` mapping is `trigger`'s lines."""
    body = "".join("    %s\n" % line for line in trigger.split("\n"))
    return "name: CI\non:\n  pull_request:\n" + body + "jobs: {a: {runs-on: x, steps: [{run: 'true'}]}}\n"


@pytest.mark.parametrize(("trigger", "base", "selected"), [
    # Types: only the events that fire on a head before merge select it.
    ("types: [closed]", "main", False),
    ("types: [labeled, edited]", "main", False),
    ("types: [ready_for_review]", "main", True),
    ("types: [closed, synchronize]", "main", True),
    # Branches: the base must match a pattern.
    ("branches: [other]", "main", False),
    ("branches: [main]\ntypes: [synchronize]", "main", True),
    ("branches: [main]\ntypes: [closed]", "main", False),
    ("branches: [Main]", "main", False),
    ("branches: ['ma*']", "main", True),
    ("branches: ['release/*']", "main", False),
    ("branches: ['release/*']", "release/x", True),
    ("branches: ['release/*']", "release/x/y", False),
    ("branches: ['release/**']", "release/x/y", True),
    ("branches: ['release/**']", "release", False),
    ("branches: ['**']", "release/x", True),
    ("branches: ['**']", "main", True),
    ("branches: [main, 'release/*']", "release/x", True),
    # A leading `**/` or middle `/**/` also matches zero segments; a `**` inside a segment does not.
    ("branches: ['**/main']", "main", True),
    ("branches: ['**/main']", "a/b/main", True),
    ("branches: ['**/main']", "xmain", False),
    ("branches: ['release/**/stable']", "release/stable", True),
    ("branches: ['release/**/stable']", "release/a/b/stable", True),
    ("branches: ['release/**/stable']", "releasestable", False),
    ("branches: ['release/**/stable']", "release/xstable", False),
    ("branches: ['releases/**-alpha']", "releases/beta/3-alpha", True),
    ("branches: ['a/**/**/b']", "a/b", True),
    # Branches-ignore: the base must match none of them.
    ("branches-ignore: [main]", "main", False),
    ("branches-ignore: [other]", "main", True),
    ("branches-ignore: ['release/**']", "release", True),
    ("branches-ignore: ['release/**']", "release/x", False),
    ("branches-ignore: ['**/main']", "main", False),
    ("branches-ignore: ['release/**/stable']", "release/stable", False),
    ("branches-ignore: ['**/main']", "xmain", True),
    ("branches-ignore: [main]\npaths: ['docs/**']", "main", False),
    ("branches: [main]\npaths: ['scripts/**']", "main", False),
    ("branches: [main]\npaths: ['docs/**']", "main", True),
])
def test_x6_branch_and_type_filters_select_for_the_base(
    tmp_path, reader_module, trigger, base, selected
):
    git_dir, head = workflow_repo(tmp_path, {**UNFILTERED, ".github/workflows/ci.yml": filtered_ci(trigger)})
    unfiltered = {path: text.split("\n", 1)[0][len("name: "):] for path, text in UNFILTERED.items()}
    expected = {**unfiltered, ".github/workflows/ci.yml": "CI"} if selected else unfiltered
    assert reader_module.expected_workflows(str(git_dir), head, ["docs/a.md"], base) == expected


@pytest.mark.parametrize(("trigger", "why"), [
    ("branches: main", "`on.pull_request.branches` is not a non-empty list of strings"),
    ("branches: []", "`on.pull_request.branches` is not a non-empty list of strings"),
    ("branches: [main, 7]", "`on.pull_request.branches` is not a non-empty list of strings"),
    ("branches: ['!main']", "branch pattern '!main' is outside the branch filter grammar"),
    ("branches: [main, '!release/x']", "branch pattern '!release/x' is outside"),
    ("branches: ['ma?n']", "branch pattern 'ma?n' is outside"),
    ("branches: ['[m]ain']", "branch pattern '[m]ain' is outside"),
    ("branches: ['mai+n']", "branch pattern 'mai+n' is outside"),
    ("branches: ['***']", "branch pattern '***' is outside"),
    ("branches: ['']", "branch pattern '' is outside"),
    ("branches: ['/main']", "branch pattern '/main' is outside"),
    ("branches: ['main/']", "branch pattern 'main/' is outside"),
    ("branches: ['release//x']", "branch pattern 'release//x' is outside"),
    ("branches-ignore: ['**//main']", "branch pattern '**//main' is outside"),
    ("branches-ignore: other", "`on.pull_request.branches-ignore` is not a non-empty list of strings"),
    ("branches-ignore: ['!main']", "branch pattern '!main' is outside"),
    ("branches: [main]\nbranches-ignore: [other]", "both `branches` and `branches-ignore`"),
    ("types: [synchronize, bogus]", "`on.pull_request.types` names an unknown type 'bogus'"),
    ("types: synchronize", "`on.pull_request.types` is not a non-empty list of strings"),
    ("types: []", "`on.pull_request.types` is not a non-empty list of strings"),
    # An unreadable filter refuses even when another filter already drops the workflow.
    ("types: [closed]\nbranches: main", "`on.pull_request.branches` is not a non-empty list"),
    ("branches: [other]\ntypes: [bogus]", "names an unknown type 'bogus'"),
])
def test_x7_an_unreadable_branch_or_type_filter_refuses(tmp_path, reader_module, trigger, why):
    git_dir, head = workflow_repo(tmp_path, {**UNFILTERED, ".github/workflows/ci.yml": filtered_ci(trigger)})
    with pytest.raises(reader_module.Refusal) as refusal:
        reader_module.expected_workflows(str(git_dir), head, ["docs/a.md"], "main")
    assert str(refusal.value).startswith("workflow_paths_unreadable: .github/workflows/ci.yml ("), refusal.value
    assert why in str(refusal.value)


@pytest.mark.parametrize("base", [None, ""])
def test_x8_a_caller_with_no_base_refuses_by_name(tmp_path, reader_module, base):
    git_dir, head = workflow_repo(tmp_path, UNFILTERED)
    with pytest.raises(reader_module.Refusal) as refusal:
        reader_module.expected_workflows(str(git_dir), head, ["docs/a.md"], base)
    assert str(refusal.value) == "workflow_base_unresolved: the pull request's base branch is %r" % (base,)


def test_identity_that_is_not_the_query_answer_refuses(world):
    result = world.reader("identity", stdin=b"{}")
    assert result.returncode == 2
    assert result.stdout.decode().strip().startswith("pr_identity_unreadable: ")


def test_identity_read_failure_refuses_by_name(world):
    stub = (world.bin / "gh").read_text().replace(
        '"labels": {"totalCount": len(pr["labels"]), "nodes": [{"name": name} for name in pr["labels"]]},',
        '"labels": {"totalCount": 1, "nodes": []},')
    (world.bin / "gh").write_text(stub)
    check_refused(identity(world, 11), "pr_identity_unreadable: labels")


def test_train_manifest_outside_the_store_parent_refuses(world):
    elsewhere = world.dir / "elsewhere" / TRAIN_ID / "train.json"
    elsewhere.parent.mkdir(parents=True)
    world.prepare()
    shutil.copyfile(world.manifest_path, elsewhere)
    os.chmod(elsewhere, 0o600)
    result = stored_train_check(world, 11, world.store, manifest=elsewhere)
    check_refused(result, "train_manifest_lock_unavailable:")
    assert not elsewhere.with_name(".lock").exists()


def test_train_manifest_with_a_second_link_refuses(world):
    world.prepare()
    os.link(world.manifest_path, world.dir / "second-link.json")
    result = stored_train_check(world, 11, world.store)
    check_refused(result, "train_manifest_unreadable: %s is not a single-link regular file" % world.manifest_path)


def test_a_manifest_whose_last_member_misses_the_final_tree_refuses(world):
    world.member(13)["expected_tree"] = world.o["E2"]
    check_refused(stored_train_check(world, 11, world.store),
                  "train_manifest_unreadable: %s: the last member's expected_tree is not final_tree"
                  % world.manifest_path)


def test_a_closed_lock_means_no_open_train(world):
    world.lock_open = False
    check_refused(stored_train_check(world, 11, world.store), "train_not_open: ")


def test_unrelated_train_mode_line_is_accepted_only_with_train(world):
    o = world.o
    world.second()
    world.prepare()
    files = world.tmp / "files.jsonl"
    files.write_text(json.dumps([FILES[12], None]) + "\n")
    common = ["unrelated", o["H2"], str(world.store), "12", "--files", str(files), "--owner", "example",
              "--repo", "repo"]
    result = world.reader(*common, "--train", str(world.manifest_path), stdin=world.state_bytes(12))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert " conditions=a,b,c,d,train " in result.stdout.decode()
    check_refused(world.reader(*common, stdin=world.state_bytes(12)), "unrelated_update_refused: e ")


# TRAIN-MULTI-STORE: a member reviewed in another seat's store, bound by the train head's trailer.

def stored_train_check(world, number, store, manifest=None, approved=None, extra=()):
    """The reader's `train` check for member `number` with `--receipts store`, on its final state read.

    `approved` is the final gate's approval the caller passes; by default the recorded one.
    """
    sha = world.world["prs"][str(number)]["head"]
    approved = approved or stored_approval(world, number)
    return world.reader("train", sha, str(store), str(number), "--manifest", str(manifest or world.manifest_path),
                        "--owner", "example", "--repo", "repo", "--approved", approved, *extra,
                        stdin=world.state_bytes(number))


def test_t1_t10_each_member_lands_from_its_own_store_and_the_log_is_the_train_scratchs(world):
    o = world.o
    other = world.two_stores(12)
    world.landing(11)
    first = world.verb("train-landed", 11)
    assert first.returncode == 0, (first.stdout, first.stderr)
    world.second()
    world.landing(12, receipts=other)
    second = world.verb("train-landed", 12, receipts=other)
    assert second.returncode == 0, (second.stdout, second.stderr)
    tip = world.main_tip()
    assert world.saved()["members"][1]["landed"] == tip
    # One line in the train scratch's trains.log; nothing beside the other seat's store.
    assert world.log.read_text().splitlines()[-1] == landed_line(world, 12, 2, o["H2"], tip, o["E2"])
    assert sorted(path.name for path in other.parent.iterdir()) == ["receipts"]


def test_t5_a_store_other_than_the_members_recorded_one_refuses_mismatch(world):
    other = world.two_stores(12)
    world.second()
    result = stored_train_check(world, 12, world.store)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout.decode().strip() == "train_manifest_store_mismatch: #12 given=%s recorded=%s" % (
        world.store, other)


def copied_train(world, scratch, home):
    """The manifest copied to `<scratch>/trains/<id>/train.json`, its home store `home`, its lock beside it."""
    manifest = scratch / "trains" / TRAIN_ID / "train.json"
    manifest.parent.mkdir(mode=0o700, parents=True)
    doc = world.saved()
    doc["receipts"] = str(home)
    manifest.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    os.chmod(manifest, 0o600)
    lock = scratch / "trains" / "open.json"
    lock.write_text(json.dumps({"id": TRAIN_ID, "manifest": str(manifest)}) + "\n")
    os.chmod(lock, 0o600)
    return manifest


def test_t6_a_manifest_whose_home_store_is_not_in_its_scratch_refuses(world):
    world.two_stores(12)
    world.prepare()
    elsewhere = world.dir / "elsewhere"
    manifest = copied_train(world, elsewhere, world.store)
    result = stored_train_check(world, 11, world.store, manifest=manifest)
    check_refused(result, "train_manifest_unreadable: %s: its home store %s is not in the train scratch %s"
                  % (manifest, world.store, elsewhere))


def test_t12_a_manifest_beside_a_lane_writable_home_store_refuses(world):
    other = world.two_stores(12)
    world.second()
    world.prepare()
    lane = world.dir / "lane"
    lane.mkdir()
    (lane / "pr-1-claude-empirical-r1.settings.json").write_text(json.dumps(
        {"sandbox": {"filesystem": {"allowWrite": [str(lane)]}}}))
    home = world.new_store("lane")
    manifest = copied_train(world, lane, home)
    result = stored_train_check(world, 12, other, manifest)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout.decode().startswith("receipt_store_lane_writable: %s " % home), result.stdout


def test_t16_a_member_pointed_at_another_approving_store_is_unbound_by_the_train_head(world):
    other = world.two_stores(12)
    third = world.new_store("seat-c")
    world.receipts(12, store=third)
    world.member(12)["receipts"] = str(third)
    world.second()
    result = stored_train_check(world, 12, third)
    check_refused(result, "train_manifest_store_unbound: #12 recorded=%s trailer=%s"
                  % (store_digest(third), store_digest(other)))


def test_t17_a_train_head_without_the_trailer_is_unbound(world):
    o = world.o
    world.two_stores(12)
    # The original train head: the final tree, no Train-Stores trailer.
    world.world["prs"][str(TRAIN_PR)]["head"] = o["HTbare"]
    result = stored_train_check(world, 11, world.store)
    check_refused(result, "train_manifest_store_unbound: #11 recorded=%s trailer=missing"
                  % store_digest(world.store))


def test_t19_a_single_family_docs_member_in_another_store_refuses_before_its_intent_line(world):
    other = world.two_stores(11, families=("claude-empirical",))
    result = stored_train_check(world, 11, other, extra=["--single-family-docs"])
    check_refused(result, "train_member_single_family_cross_store: #11")
    assert sorted(path.name for path in other.parent.iterdir()) == ["receipts"]
    assert world.saved()["state"] == "formed"


@pytest.mark.parametrize("value", ["", "receipts", 7])
def test_a_home_store_that_is_not_an_absolute_path_is_unreadable(world, value):
    world.two_stores(12)
    world.manifest["receipts"] = value
    check_refused(stored_train_check(world, 11, world.store),
                  "train_manifest_unreadable: %s: receipts" % world.manifest_path)


D11 = "ab" * 32
D12 = "cd" * 32
OID11 = "1a" * 20
OID12 = "2b" * 20
T11 = "#11=%s:%s" % (D11, OID11)
T12 = "#12=%s:%s" % (D12, OID12)


@pytest.mark.parametrize(("message", "why"), [
    ("train\n\nTrain-Stores: %s %s\n" % (T11, T12), None),
    ("train\n\nTrain-Members: x\n", "missing"),
    ("train\n\n- Train-Stores: %s %s\n" % (T11, T12), "missing"),
    ("train\n\ntrain-stores: %s %s\n" % (T11, T12), "malformed"),
    ("train\n\nTrain-Stores:  %s %s\n" % (T11, T12), "malformed"),
    ("train\n\nTrain-Stores: %s %s \n" % (T11, T12), "malformed"),
    ("train\n\nTrain-Stores:%s %s\n" % (T11, T12), "malformed"),
    ("train\n\nTrain-Stores: #11=%s:%s %s\n" % (D11.upper(), OID11, T12), "malformed"),
    ("train\n\nTrain-Stores: #11=%s:%s %s\n" % (D11[:63], OID11, T12), "malformed"),
    ("train\n\nTrain-Stores: #011=%s:%s %s\n" % (D11, OID11, T12), "malformed"),
    ("train\n\nTrain-Stores: %s #11=%s:%s\n" % (T11, D12, OID12), "malformed"),
    ("train\n\nTrain-Stores: %s\nTrain-Stores: %s\n" % (T11, T12), "malformed"),
    ("train\n\nTrain-Stores: #11=%s %s\n" % (D11, T12), "malformed"),
    ("train\n\nTrain-Stores: #11=%s:%s %s\n" % (D11, OID11.upper(), T12), "malformed"),
    ("train\n\nTrain-Stores: #11=%s:%s %s\n" % (D11, OID11[:39], T12), "malformed"),
    ("train\n\nTrain-Stores: #11=%s::%s %s\n" % (D11, OID11, T12), "malformed"),
    ("train\n\nTrain-Stores: #11=%s:%s:%s %s\n" % (D11, OID11, OID11, T12), "malformed"),
], ids=["valid", "no-line", "bullet", "lower-case-key", "two-spaces", "trailing-space", "no-space", "upper-hex",
        "short-hex", "leading-zero", "repeated-number", "two-lines", "no-approval", "upper-approval",
        "short-approval", "two-colons", "two-approvals"])
def test_the_train_stores_trailer_grammar_and_its_near_misses(reader_module, message, why):
    tokens, reason = reader_module.train_store_tokens(message)
    if why is None:
        assert (tokens, reason) == ([(11, D11, OID11), (12, D12, OID12)], None)
    else:
        assert (tokens, reason) == (None, why)


@pytest.mark.parametrize(("trailer", "detail"), [
    ("%s %s" % (T12, T11), "trailer=malformed"),
    (T11, "trailer=malformed"),
    ("%s #12=%s:%s" % (T11, D11, OID12), "trailer=%s" % D11),
], ids=["out-of-order", "a-member-missing", "another-store"])
def test_the_trailer_binds_every_member_in_order_to_its_own_store(reader_module, trailer, detail):
    doc = {"members": [{"pr": 11}, {"pr": 12}]}
    store = "/seat/receipts"
    assert reader_module.train_store_digest(store) == hashlib.sha256(store.encode("utf-8")).hexdigest()
    with pytest.raises(reader_module.Refusal) as refusal:
        reader_module.train_store_bound(doc, 12, store, "train\n\nTrain-Stores: %s\n" % trailer)
    assert str(refusal.value) == "train_manifest_store_unbound: #12 recorded=%s %s" % (
        reader_module.train_store_digest(store), detail)


def stored_approval(world, number) -> str:
    """The approval the manifest records for member `number`: its approved_head, else its reviewed head."""
    member = world.member(number)
    return member.get("approved_head", member["head"])


@pytest.mark.parametrize(("message", "why"), [
    ("train\n\nTrain-Home-Store: %s\n" % D11, None),
    ("train\n\nTrain-Stores: #11=%s:%s\n" % (D11, OID11), "missing"),
    ("train\n\n- Train-Home-Store: %s\n" % D11, "missing"),
    ("train\n\ntrain-home-store: %s\n" % D11, "malformed"),
    ("train\n\nTrain-Home-Store:  %s\n" % D11, "malformed"),
    ("train\n\nTrain-Home-Store: %s \n" % D11, "malformed"),
    ("train\n\nTrain-Home-Store:%s\n" % D11, "malformed"),
    ("train\n\nTrain-Home-Store: %s\n" % D11.upper(), "malformed"),
    ("train\n\nTrain-Home-Store: %s\n" % D11[:63], "malformed"),
    ("train\n\nTrain-Home-Store: %s %s\n" % (D11, D12), "malformed"),
    ("train\n\nTrain-Home-Store: %s\nTrain-Home-Store: %s\n" % (D11, D11), "malformed"),
], ids=["valid", "no-line", "bullet", "lower-case-key", "two-spaces", "trailing-space", "no-space", "upper-hex",
        "short-hex", "two-tokens", "two-lines"])
def test_the_train_home_store_trailer_grammar_and_its_near_misses(reader_module, message, why):
    digest, reason = reader_module.train_home_token(message)
    if why is None:
        assert (digest, reason) == (D11, None)
    else:
        assert (digest, reason) == (None, why)


def test_t20_a_clean_round_on_the_update_head_after_land_refuses_approval_changed(world):
    # land printed member 12's line at H2 with the recorded approval A2; then B
    # gains a clean exact-head round for H2, so the final gate approves H2.
    o = world.o
    other = world.two_stores(12)
    world.second()
    world.receipts(12, store=other, reviewed_head=o["H2"], round=3)
    result = stored_train_check(world, 12, other, approved=o["H2"])
    check_refused(result, "train_member_approval_changed: #12 approved=%s, the train recorded %s"
                  % (o["H2"], o["A2"]))
    assert not world.log.exists()
    assert world.saved()["state"] == "landing"
    assert "landed" not in world.member(12) and "landed" not in world.saved()["members"][1]


def test_t21_the_reader_acts_on_the_final_gates_single_family_decision_not_its_own(world):
    # B holds only the Claude-family docs approval when the caller's gate reads
    # it; the Sol receipt arrives before the train check: a recomputation there
    # would see two families.
    other = world.two_stores(11, families=("claude-empirical",))
    world.receipts(11, families=("sol",), store=other)
    result = stored_train_check(world, 11, other, extra=["--single-family-docs"])
    check_refused(result, "train_member_single_family_cross_store: #11")
    assert (other / "pr-11-sol-r2" / "review-run.json").exists()
    assert sorted(path.name for path in other.parent.iterdir()) == ["receipts"]
    assert world.saved()["state"] == "formed"


def test_t22_a_manifest_whose_recorded_approval_was_edited_is_unbound_by_the_train_head(world):
    o = world.o
    other = world.two_stores(12)
    world.second()
    # B approves H2 exactly; the manifest's recorded approval is edited from A2 to H2.
    world.receipts(12, store=other, reviewed_head=o["H2"], round=3)
    world.member(12)["approved_head"] = o["H2"]
    result = stored_train_check(world, 12, other, approved=o["H2"])
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout.decode().strip() == "train_manifest_approval_unbound: #12 recorded=%s trailer=%s" % (
        o["H2"], o["A2"])


def test_t24_a_manifest_copied_under_the_member_stores_parent_is_home_unbound(world):
    # The member is reviewed in B and approved single-family docs there; its
    # manifest and lock are copied under B's parent with only the home store
    # changed to B, which would make B the home store the cross-store check reads.
    other = world.two_stores(11, families=("claude-empirical",))
    world.prepare()
    manifest = copied_train(world, other.parent, other)
    result = stored_train_check(world, 11, other, manifest=manifest, extra=["--single-family-docs"])
    check_refused(result, "train_manifest_home_unbound: recorded=%s trailer=%s"
                  % (store_digest(other), store_digest(world.store)))
    assert sorted(path.name for path in other.parent.iterdir()) == ["receipts", "trains"]
    assert json.loads(manifest.read_text())["state"] == "formed"


@pytest.mark.parametrize("shape", ["missing", "repeated", "malformed"])
def test_t26_a_train_head_whose_home_store_trailer_is_not_one_valid_line_is_unbound(world, shape):
    world.two_stores(12)
    home = "Train-Home-Store: %s" % store_digest(world.store)
    lines = {
        "missing": [],
        "repeated": [home, home],
        "malformed": ["Train-Home-Store: %s" % store_digest(world.store).upper()],
    }[shape]
    world.train_head({11: world.store, 12: world.dir / "seat-b" / "receipts", 13: world.store}, home_lines=lines)
    check_refused(stored_train_check(world, 11, world.store), "train_manifest_home_unbound: recorded=%s trailer=%s"
                  % (store_digest(world.store), "missing" if shape == "missing" else "malformed"))


@pytest.mark.parametrize("extra", [
    [],
    ["--single-family-docs"],
    ["--approved", "A1-upper"],
    ["--approved", "A1-short"],
    ["--approved"],
], ids=["no-approved", "flag-without-approved", "upper-hex", "short-hex", "no-value"])
def test_t27_train_without_a_valid_approved_head_is_a_usage_error(world, extra):
    a1 = world.o["A1"]
    extra = [{"A1-upper": a1.upper(), "A1-short": a1[:39]}.get(word, word) for word in extra]
    world.prepare()
    before = world.manifest_path.read_bytes()
    result = world.reader("train", a1, str(world.store), "11", "--manifest", str(world.manifest_path),
                          "--owner", "example", "--repo", "repo", *extra, stdin=world.state_bytes(11))
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout == b""
    assert b"usage: review_receipts.py" in result.stderr
    assert world.manifest_path.read_bytes() == before
    assert not world.log.exists()
    assert world.calls() == []


def storeless_train(world, scratch):
    """The manifest copied to `<scratch>/trains/<id>/train.json` with every `receipts` key removed, its lock beside it."""
    manifest = scratch / "trains" / TRAIN_ID / "train.json"
    manifest.parent.mkdir(mode=0o700, parents=True)
    doc = world.saved()
    del doc["receipts"]
    for member in doc["members"]:
        del member["receipts"]
    manifest.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    os.chmod(manifest, 0o600)
    lock = scratch / "trains" / "open.json"
    lock.write_text(json.dumps({"id": TRAIN_ID, "manifest": str(manifest)}) + "\n")
    os.chmod(lock, 0o600)
    return manifest


def test_t28_a_store_less_copy_on_a_trailer_free_train_head_is_unreadable(world):
    # The train head rewritten with the final tree and no Train-Stores or
    # Train-Home-Store trailer, and the manifest and lock copied under B's
    # parent with every `receipts` key removed. A record without stores is
    # never read as one formed before them: the reader's train check does not
    # act on it, and nothing is written beside B.
    other = world.two_stores(11, families=("claude-empirical",))
    world.train_head({11: other, 12: world.store, 13: world.store}, trailer=False)
    world.prepare()
    manifest = storeless_train(world, other.parent)
    reader = stored_train_check(world, 11, other, manifest)
    assert reader.returncode == 2, (reader.stdout, reader.stderr)
    assert reader.stdout.decode().strip() == "train_manifest_unreadable: %s: receipts" % manifest
    assert sorted(path.name for path in other.parent.iterdir()) == ["receipts", "trains"]
    assert not world.log.exists()
    assert json.loads(manifest.read_text())["state"] == "formed"


def test_t8_a_record_without_stores_is_unreadable_in_the_reader(world):
    # The record in its own scratch, on a train head with no store trailer:
    # never read as a train formed before the stores.
    world.train_head({number: world.store for number in (11, 12, 13)}, trailer=False)
    del world.manifest["receipts"]
    for member in world.manifest["members"]:
        del member["receipts"]
    result = stored_train_check(world, 11, world.store)
    check_refused(result, "train_manifest_unreadable: %s: receipts" % world.manifest_path)
    assert not world.log.exists()
    assert world.saved()["state"] == "formed"


@pytest.mark.parametrize(("case", "reason"), [
    ("home store missing", "receipts"),
    ("every store missing", "receipts"),
    ("member store missing", "member 2 receipts"),
])
def test_a_record_without_a_store_key_is_unreadable(world, case, reason):
    if case == "member store missing":
        del world.member(12)["receipts"]
    else:
        del world.manifest["receipts"]
    if case == "every store missing":
        for member in world.manifest["members"]:
            del member["receipts"]
    check_refused(stored_train_check(world, 11, world.store, approved=world.o["A1"]),
                  "train_manifest_unreadable: %s: %s" % (world.manifest_path, reason))
    assert not world.log.exists()


# TRAIN-CANCELLED-DUP-RUN through the train certificate: L5 and L6 pass
# post_ready_runs_green no head branch, so neither supersedes a cancelled run:
# #1405's shape refuses at both until the cancelled run is re-run. train_pr.py's
# certify, bound to the train's own branch, passes over it (test_train_pr.py).
LATER = "2026-10-25T10:02:00Z"
# The cancelled run's last update in #1405's shape, re-cut: after LATER, so the
# later success was created while the cancelled run was alive.
CANCELLED_AT = "2026-10-25T10:02:20Z"
# The trigger scope of member two's runs on its reviewed head: pull_request
# runs of its branch in this repository. The stub names no head branch for a
# head that is no pull request's current head, so these runs carry their own.
MEMBER_TWO_SCOPE = {"event": "pull_request", "head_branch": "roll/two",
                    "head_repository": {"full_name": "example/repo"}}


def scoped(entry, **change):
    return {**entry, **MEMBER_TWO_SCOPE, **change}


def attempt(entry, **change):
    """A run as GitHub lists it on a re-fire: its first attempt, last updated at CANCELLED_AT."""
    return {**entry, "run_attempt": 1, "updated_at": CANCELLED_AT, "pull_requests": [], **change}


def test_m47_a_cancelled_member_run_is_judged_at_l6_with_no_binding(world):
    """#1405's shape on the member's reviewed head refuses: L6 passes no head branch (rule 1)."""
    o = world.o
    world.second()
    world.world["runs"][o["A2"]] = [
        attempt(scoped(run_entry(124, o["A2"], CI, created=LATER))),
        attempt(scoped(run_entry(121, o["A2"], CI, conclusion="cancelled"))),
        scoped(run_entry(122, o["A2"], SKILLS)),
        scoped(run_entry(123, o["A2"], LINT)),
    ]
    world.world["jobs"]["121"] = [{"name": "test", "conclusion": "cancelled", "steps": []}]
    result = stored_train_check(world, 12, world.store)
    check_refused(result, "train_member_ci_refused: e workflow run 121 status='completed' conclusion='cancelled'")
    assert b"superseded:" not in result.stderr


def train_refire(world, cancelled=None, success=None):
    """#1405's shape on the train head: CI run 501 cancelled by the re-fire, CI run 504 green."""
    o = world.o
    world.world["runs"][o["HT"]] = [
        attempt(run_entry(504, o["HT"], CI, created=LATER), **(success or {})),
        attempt(run_entry(501, o["HT"], CI, conclusion="cancelled"), **(cancelled or {})),
        run_entry(502, o["HT"], SKILLS),
        run_entry(503, o["HT"], LINT),
    ]
    world.world["jobs"]["501"] = [{"name": "test", "conclusion": "cancelled", "steps": []}]


def test_m48_a_cancelled_train_run_is_judged_at_l5_with_no_binding(world):
    """#1405's shape on the train head refuses at L5: no head branch is passed (rule 1)."""
    train_refire(world)
    result = stored_train_check(world, 11, world.store)
    check_refused(result, "train_ci_refused: e workflow run 501 status='completed' conclusion='cancelled'")
    assert b"superseded:" not in result.stderr


def test_m49_a_lone_cancelled_member_run_refuses(world):
    o = world.o
    world.second()
    world.world["runs"][o["A2"]][0]["conclusion"] = "cancelled"
    check_refused(stored_train_check(world, 12, world.store),
            "train_member_ci_refused: e workflow run 121 status='completed' conclusion='cancelled'")


def test_m50_a_cancelled_run_on_another_head_refuses_on_its_head_before_any_supersession(world):
    """Identity is checked on every run first: a later success never hides a run naming another head."""
    o = world.o
    world.second()
    world.world["runs"][o["A2"]] = [
        attempt(scoped(run_entry(124, o["A2"], CI, created=LATER))),
        attempt(scoped(run_entry(121, "f" * 40, CI, conclusion="cancelled"))),
        scoped(run_entry(122, o["A2"], SKILLS)),
        scoped(run_entry(123, o["A2"], LINT)),
    ]
    check_refused(stored_train_check(world, 12, world.store), "train_member_ci_refused: e workflow run 121 names head %r" % ("f" * 40))


@pytest.mark.parametrize("path", [None, ""])
def test_m51_a_cancelled_member_run_and_a_later_success_with_no_path_refuse(world, path):
    o = world.o
    world.second()
    world.world["runs"][o["A2"]] = [
        scoped(run_entry(125, o["A2"], CI, created=LATER), path=path),
        scoped(run_entry(124, o["A2"], CI, conclusion="cancelled"), path=path),
        scoped(run_entry(121, o["A2"], CI)),
        scoped(run_entry(122, o["A2"], SKILLS)),
        scoped(run_entry(123, o["A2"], LINT)),
    ]
    check_refused(stored_train_check(world, 12, world.store),
            "train_member_ci_refused: e workflow run 124 status='completed' conclusion='cancelled'")


@pytest.mark.parametrize("change", [
    {"event": "push"},
    {"head_branch": "roll/other"},
    {"head_repository": {"full_name": "fork/repo"}},
], ids=["r-push-event", "s-other-head-branch", "t-other-head-repository"])
def test_m52_a_later_member_success_from_another_trigger_supersedes_nothing(world, change):
    """(r) (s) (t) at L6: a later same-path success from another event, branch or repository refuses."""
    o = world.o
    world.second()
    world.world["runs"][o["A2"]] = [
        attempt(scoped(run_entry(124, o["A2"], CI, created=LATER), **change)),
        attempt(scoped(run_entry(121, o["A2"], CI, conclusion="cancelled"))),
        scoped(run_entry(122, o["A2"], SKILLS)),
        scoped(run_entry(123, o["A2"], LINT)),
    ]
    world.world["jobs"]["121"] = [{"name": "test", "conclusion": "cancelled", "steps": []}]
    result = stored_train_check(world, 12, world.store)
    check_refused(result, "train_member_ci_refused: e workflow run 121 status='completed' conclusion='cancelled'")
    assert b"superseded:" not in result.stderr


@pytest.mark.parametrize("field", ["event", "head_branch"])
def test_m53_a_member_run_pair_missing_a_trigger_part_supersedes_nothing(world, field):
    """(u) at L6: a cancelled run and a later success that both lack event (or head_branch) refuse."""
    o = world.o
    world.second()
    world.world["runs"][o["A2"]] = [
        attempt(scoped(run_entry(124, o["A2"], CI, created=LATER), **{field: None})),
        attempt(scoped(run_entry(121, o["A2"], CI, conclusion="cancelled"), **{field: None})),
        scoped(run_entry(122, o["A2"], SKILLS)),
        scoped(run_entry(123, o["A2"], LINT)),
    ]
    world.world["jobs"]["121"] = [{"name": "test", "conclusion": "cancelled", "steps": []}]
    result = stored_train_check(world, 12, world.store)
    check_refused(result, "train_member_ci_refused: e workflow run 121 status='completed' conclusion='cancelled'")
    assert b"superseded:" not in result.stderr


@pytest.mark.parametrize("verb", ["train-landing", "train-landed", "train-unconfirmed"])
@pytest.mark.parametrize("unsafe", [False, True])
def test_reader_exclusion(world, verb, unsafe):
    world.prepare()
    path = world.manifest_path
    before = path.read_bytes()
    marker = world.trains / "open.json"
    opened = marker.read_bytes()
    args = [verb, world.o["A1"], str(world.store), "11", "--manifest", str(path)]
    if verb != "train-landing":
        args += ["--owner", "example", "--repo", "repo"]
    if verb == "train-unconfirmed":
        args += ["--stage", "train_landed_interrupted"]
    side = path.with_name(".lock")
    side.touch(mode=0o600)
    with side.open("rb") as lock:
        if unsafe:
            side.chmod(0o640)
        else:
            fcntl.flock(lock, fcntl.LOCK_EX)
        result = world.invoke(*args)
    assert result.returncode == (2 if verb == "train-landing" else TRAIN_HALTED), result.stdout
    reason = b"train_manifest_lock_unavailable:" if unsafe else b"train_manifest_busy:"
    assert reason in result.stdout, result.stdout
    assert path.read_bytes() == before and marker.read_bytes() == opened and not world.log.exists()


@pytest.mark.parametrize("case", ["symlink", "hardlink", "fifo", "mode", "owner", "directory",
                                  "dir-owner", "dir-mode", "manifest-link", "replaced", "moved"])
def test_unsafe_binding(world, monkeypatch, case):
    for key in receipt_rig.TEMP_VARIABLES:
        monkeypatch.delenv(key, raising=False)
    for key, value in world.environ().items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(tempfile, "tempdir", str(world.tmp))
    reader_module = load_reader(world)
    world.prepare()
    path = world.manifest_path
    side = path.with_name(".lock")
    target = world.dir / "target"
    target.write_bytes(b"unchanged")
    target.chmod(0o600)
    original = path.read_bytes()
    locks = reader_module.train_locks()
    if case == "symlink":
        side.symlink_to(target)
    elif case == "hardlink":
        os.link(target, side)
    elif case == "fifo":
        os.mkfifo(side, 0o600)
    elif case == "directory":
        side.mkdir(mode=0o700)
    elif case == "mode":
        side.touch(mode=0o600)
        side.chmod(0o644)
    elif case == "dir-mode":
        path.parent.chmod(0o755)
    elif case == "manifest-link":
        saved = world.dir / "real.json"
        path.rename(saved)
        path.symlink_to(saved)
    elif case in ("owner", "dir-owner"):
        # Foreign uid at the stat boundary, without privileged chown.
        side.touch(mode=0o600)
        foreign = (side if case == "owner" else path.parent).stat()
        fstat = os.fstat

        def status(fd):
            info = fstat(fd)
            if os.path.samestat(info, foreign):
                fields = list(info)
                fields[4] += 1
                return os.stat_result(fields)
            return info

        monkeypatch.setattr(os, "fstat", status)
    else:
        flock = fcntl.flock

        def swap(fd, flags):
            flock(fd, flags)
            if case == "replaced":
                side.rename(world.dir / "old")
                side.touch(mode=0o600)
            else:
                path.parent.rename(world.dir / "old")
                path.parent.mkdir(mode=0o700)
                path.write_bytes(original)
                (world.dir / "old" / ".lock").rename(side)

        monkeypatch.setattr(locks.fcntl, "flock", swap)
    reads = []
    read = reader_module._read_regular

    def observe(name, *args, **kwargs):
        reads.append(name)
        return read(name, *args, **kwargs)

    monkeypatch.setattr(reader_module, "_read_regular", observe)
    reason = "train_manifest_unreadable" if case == "manifest-link" else "train_manifest_lock_unavailable"
    with pytest.raises(reader_module.Refusal, match="^" + reason + ":"):
        reader_module.train_landing(world.o["A1"], str(world.store), 11, str(path))
    assert not reads or case == "manifest-link", "manifest read before binding validation"
    assert path.read_bytes() == original and target.read_bytes() == b"unchanged"
    if case == "manifest-link":
        assert path.is_symlink()


@pytest.mark.parametrize("name", ["20261101t120000Z-abc123", "20261101T120000Z-ABC123",
                                  TRAIN_ID + " ", TRAIN_ID[:-1], "train", "../" + TRAIN_ID])
def test_reader_id_grammar(world, name):
    world.prepare()
    path = world.trains / name / "train.json"
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if not path.exists():
        path.write_bytes(world.manifest_path.read_bytes())
    result = world.invoke("train-landing", world.o["A1"], str(world.store), "11", "--manifest", str(path))
    check_refused(result, "train_manifest_lock_unavailable:")
    assert not path.with_name(".lock").exists()
