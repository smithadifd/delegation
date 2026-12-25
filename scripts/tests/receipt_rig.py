"""A scratch copy of the two gated commands and their receipt reader, for tests.

The gated commands refuse a receipt store under a temp root, and pytest's
`tmp_path` is under one. So every test runs a copy of the scripts whose
`receipt-temp-roots.txt` names only `<tmp>/lane-tmp`, with `TMPDIR` set to
that directory, and builds its stores beside it. The copy's
`receipt-sandbox-roots.txt` is the production file: its roots are under the
test's `HOME`. The production scripts and their data files are never changed;
RECEIPT_SCRIPTS_UNDER_TEST points the copy at another source (a mutated copy,
or another checkout).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import tempfile
import sys

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(os.environ.get("RECEIPT_SCRIPTS_UNDER_TEST", ROOT / "scripts"))
COPIED = (
    "merge-pr.sh",
    "review_receipts.py",
    "train_lock.py",
    "apply-reviewed-patch.sh",
    "apply_reviewed_patch.py",
    "lane_roots.py",
    "base_in_head.py",
    "merge_pr_runs.py",
    "merge-pr-expected-skips.guard.json",
    "review_records.py",
    "merge_pr_records.py",
    "check-review-gate-vendor.py",
    "check-ledger-vendor.py",
    "merge_pr_decisions.py",
    "receipt-sandbox-roots.txt",
    "receipt-lane-folders.txt",
)
# The inventory parser condition (e) loads from beside the reader, and the
# main tree proof predicate the train readers load for a ci.yml push run.
CI_COPIED = ("check-suite-inventory.py", "suite_exemptions.py", "main_tree_proof.py")
TEMP_ROOTS_FILE = "receipt-temp-roots.txt"
LANE_TMP = "lane-tmp"
# The adapters part's lane-folders list. A rig copies it when the source tree
# has it and goes on when it does not (a tree without the adapters part); the
# reader, never a rig, decides what a missing list means.
LANE_FOLDERS = "receipt-lane-folders.txt"
# Variables a child could fall back to for its temp directory, or a lane-only one.
TEMP_VARIABLES = ("TMPDIR", "TEMP", "TMP", "CLAUDE_CODE_TMPDIR")


def hoard_workflows(data):
    """Synthetic local workflow files for the three captured PR workflows."""
    return {run["path"]: "name: %s\non: [pull_request]\n" % run["name"]
            for run in data["workflow_runs"] if run["event"] == "pull_request"}


def hoard_pr():
    """Fresh run and job pages for each test, including the unbound dynamic run."""
    path = ROOT / "scripts/tests/fixtures/merge-pr-runs/hoard-pr-511.json"
    return json.loads(path.read_text(encoding="utf-8"))


def make(tmp: Path, source: Path = SOURCE, *, records: bool = False) -> Path:
    """Keep shared consumers' layout; isolate the records loader's git root when needed."""
    root = Path(tmp) / "toolkit-copy" if records else Path(tmp)
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    for name in COPIED:
        if source_lacks(Path(source) / name):
            continue
        shutil.copy2(Path(source) / name, scripts / name)
    shutil.copy2(Path(source).parent / "guard-paths.json", scripts.parent / "guard-paths.json")
    if (Path(source).parent / "guard-paths.d").is_dir():
        shutil.copytree(Path(source).parent / "guard-paths.d", scripts.parent / "guard-paths.d")
    (scripts / "ci").mkdir()
    for name in CI_COPIED:
        shutil.copy2(Path(source) / "ci" / name, scripts / "ci" / name)
    write_temp_roots(scripts, [Path(tmp) / LANE_TMP])
    if records:
        stage_records(scripts, source)
    return scripts


def source_lacks(path: Path) -> bool:
    """Whether `path` is the lane-folders list and the source tree has no entry there."""
    return Path(path).name == LANE_FOLDERS and not os.path.lexists(path)


def write_temp_roots(scripts: Path, roots) -> None:
    (Path(scripts) / TEMP_ROOTS_FILE).write_text(
        "# test rig: the temp roots this copy refuses\n" + "".join(f"{root}\n" for root in roots),
        encoding="utf-8",
    )


# Where merge-pr.sh appends its unrelated-update fallback outcomes in a test.
FALLBACK_LOG = "merge-pr-fallback.jsonl"
# Where merge-pr.sh appends its refusals and confirmed merges in a test.
REFUSAL_LOG = "merge-pr-refusals.jsonl"
# The independent v2 decisions evidence file; never inherit a real override.
DECISIONS_LOG = "merge-pr-decisions-v2.jsonl"


def mkdir_private(path: Path) -> Path:
    """Create `path` (and its parents) mode 0700, whatever the umask, and check it."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    status = os.stat(path)
    assert stat.S_ISDIR(status.st_mode), path
    assert stat.S_IMODE(status.st_mode) == 0o700, (path, oct(status.st_mode))
    assert status.st_uid == os.getuid(), path
    return Path(path)


def env(tmp: Path, **overrides) -> dict:
    """The environment for a gated command: TMPDIR is `<tmp>/lane-tmp`, which exists, 0700.

    TEMP, TMP and CLAUDE_CODE_TMPDIR are dropped so a child's gettempdir()
    can only be `<tmp>/lane-tmp`. merge-pr.sh's fallback, refusal and v2
    decisions logs go to `<tmp>/merge-pr-fallback.jsonl`,
    `<tmp>/merge-pr-refusals.jsonl` and `<tmp>/merge-pr-decisions-v2.jsonl`,
    never inherited overrides or the user's state directory.
    An override of None drops that variable.
    """
    lane = mkdir_private(Path(tmp) / LANE_TMP)
    environ = {key: value for key, value in os.environ.items()
               if key not in (*TEMP_VARIABLES, "LEDGER_DB")}
    environ["TMPDIR"] = str(lane)
    environ["MERGE_PR_FALLBACK_LOG"] = str(Path(tmp) / FALLBACK_LOG)
    environ["MERGE_PR_REFUSAL_LOG"] = str(Path(tmp) / REFUSAL_LOG)
    environ["MERGE_PR_DECISIONS_LOG"] = str(Path(tmp) / DECISIONS_LOG)
    for key, value in overrides.items():
        if value is None:
            environ.pop(key, None)
        else:
            environ[key] = str(value)
    return environ


def decisions_home(monkeypatch, tmp: Path, inherited: bool):
    """Two sandbox sentinels catch both HOME fallback and an inherited override."""
    home = tmp / "home"
    state = home / ".local/state/merge-pr"
    state.mkdir(parents=True)
    (state / "decisions-shadow-v2.jsonl").write_bytes(b"HOME sentinel")
    sentinel = tmp / "inherited-log"
    sentinel.write_bytes(b"override sentinel")
    monkeypatch.setenv("HOME", str(home))
    if inherited:
        monkeypatch.setenv("MERGE_PR_DECISIONS_LOG", str(sentinel))
    else:
        monkeypatch.delenv("MERGE_PR_DECISIONS_LOG", raising=False)
    return home, sentinel, home_snapshot(home)


def home_snapshot(home: Path):
    return {str(path.relative_to(home)): path.read_bytes() if path.is_file() else None
            for path in home.rglob("*")}


def assert_decisions_home(context):
    home, sentinel, before = context
    assert sentinel.read_bytes() == b"override sentinel"
    assert home_snapshot(home) == before


def stage_records(scripts: Path, source: Path = SOURCE) -> None:
    """A real pinned loader in its own git tree, outside all fixture stores."""
    root = scripts.parent
    lib = root / "skills" / "_lib"
    lib.mkdir(parents=True, exist_ok=True)
    for name in ("review_records.py", "merge_pr_records.py", "merge_pr_runs.py",
                 "merge-pr-expected-skips.guard.json",
                 "check-review-gate-vendor.py", "check-ledger-vendor.py"):
        shutil.copy2(source / name, scripts / name)
    shutil.copy2(source.parent / "review-gate-vendor.pin", root / "review-gate-vendor.pin")
    shutil.copy2(source.parent / "skills/_lib/review_gate_loader.py", lib / "review_gate_loader.py")
    shutil.copytree(source.parent / "skills/_lib/review_gate", lib / "review_gate",
                    ignore=shutil.ignore_patterns("__pycache__"))
    git(root, "init", "-q")
    git(root, "add", "skills/_lib/review_gate")


def recordable_receipt(lane, head, patch_sha, *, pr=7, repo="example/repo", files=None):
    """Current runner-shaped v2 bytes; no production synthesis of legacy receipts."""
    import test_review_records as fixtures
    doc = fixtures.receipt(lane, head=head)
    files = (TARGET,) if files is None else files
    claude = lane == "claude-empirical"
    model = "claude-sonnet-5-5" if claude else "openai-codex/gpt-6.1-sol"
    doc.update(
        pr=pr, pr_repo=repo, reviewed_patch_sha256=patch_sha, tier="docs",
        class_claimed="docs", class_from_diff="docs", served_model=model,
        requested_model=model, requested_effort="medium" if claude else None,
        requested_thinking=None if claude else "low",
        changed_files_sha256=hashlib.sha256(
            b"".join(path.encode() + b"\0" for path in sorted(set(files)))).hexdigest(),
    )
    return doc


APPLY_CHILD = r'''
import json, os, sys
config = json.loads(sys.argv[1])
sys.dont_write_bytecode = True
sys.path.insert(0, config["scripts"])
import apply_reviewed_patch as apply
import review_records
rg = review_records.review_gate()
check = rg.store.StoreCheck(
    config["temp_roots"], str(rg.store.DATA_DIR / rg.store.SANDBOX_ROOTS_FILE),
    environ=os.environ, gettempdir=lambda: config["lane_tmp"])
if config.get("setup"):
    exec(config["setup"])
if config.get("before_recheck"):
    original_gate = apply.gate
    def gate(*args):
        original_gate(*args)
        exec(config["before_recheck"])
    apply.gate = gate
try:
    print(apply.apply(config["argv"], store_check=check, plugin_check=check))
except apply.Refusal as exc:
    print("apply-reviewed-patch: refused: " + str(exc), file=sys.stderr)
    raise SystemExit(2)
'''


def write_reviewed_patch(receipt: Path, data: bytes) -> Path:
    """Write the runner's original bytes under this canonical requested-lane stem."""
    stem = receipt.parent.name
    for suffix in ("-settled", "-adjudicated", "-reparsed"):
        stem = stem.removesuffix(suffix)
    path = receipt.parents[2] / f"{stem}.patch"
    path.write_bytes(data)
    return path


class ApplyAuthority:
    """Fixture-owned plugin, real writer and exact inline receipt attachments."""
    def __init__(self, tmp, *, url=None, fixture=None):
        import test_review_records as fixtures
        self.fixture = fixture if fixture is not None else fixtures.Fixture(
            tmp, items=["it-pr", "it-other"], links=[("it-pr", url or URL)])
        self.outcomes = {}

    def publish(self, path):
        path = Path(path)
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if sha not in self.outcomes:
            outcome = self.fixture.write(path, sha)
            assert outcome[0] in {"written", "already_recorded"}, (str(path), outcome)
            self.outcomes[sha] = outcome
        return sha

    def publish_store(self, store):
        for path in sorted(Path(store).rglob("review-run.json")):
            if not path.is_symlink():
                self.publish(path)

    def run(self, scripts, argv, *, environ, before_recheck="", setup=""):
        fixture = self.fixture
        config = dict(scripts=str(scripts), argv=list(map(str, argv)),
                      temp_roots=str(fixture.temp_roots), lane_tmp=str(fixture.lane_tmp),
                      before_recheck=before_recheck, setup=setup)
        child_env = {**environ, "LEDGER_DB": fixture.db,
                     "PATH": f"{fixture.plugin / 'bin'}:{environ['PATH']}"}
        return subprocess.run([sys.executable, "-I", "-B", "-c", APPLY_CHILD, json.dumps(config)],
                              env=child_env, capture_output=True, text=True)


def in_process_tempdir(monkeypatch, tmp: Path):
    """Generator for a fixture: in this process, gettempdir() is `<tmp>/lane-tmp` until teardown.

    tempfile caches its answer, so the cache is cleared before the test and
    again after it, before monkeypatch restores the environment.
    """
    lane = mkdir_private(Path(tmp) / LANE_TMP)
    for key in TEMP_VARIABLES:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TMPDIR", str(lane))
    tempfile.tempdir = None
    try:
        yield lane
    finally:
        tempfile.tempdir = None


# A recording stand-in for scripts/review_records.py, the ledger shadow writer
# scripts/review runs once per published receipt when LEDGER_DB is set. The real
# writer refuses a database or plugin root under a temp root, as every pytest
# tmp_path is, so runner tests put this beside a runner copy instead. It works
# only under REVIEW_RECORDS_STUB_DIR (else it prints nothing and exits 1): it
# appends one JSON record per call to calls.jsonl there, what the writer would
# see at that moment (its argv, the document's bytes and whether the store index
# already lists them), then acts on stub.json there:
#   line     the stdout line, `{relative}` filled in (default a written line)
#   exit     the exit status (default 0)
#   action   "sleep" (for `seconds`), "terminate_parent" (SIGTERM to the
#            runner, then sleep), or "crash" (raise, no stdout line)
STANDIN_DIR = "REVIEW_RECORDS_STUB_DIR"
STANDIN_WRITER = r"""#!/usr/bin/env python3
import hashlib, json, os, signal, sys, time
from pathlib import Path

stub = os.environ.get("REVIEW_RECORDS_STUB_DIR")
if not stub:
    raise SystemExit(1)
stub = Path(stub)
argv = sys.argv[1:]
doc = Path(argv[argv.index("--doc") + 1])
data = doc.read_bytes()
digest = hashlib.sha256(data).hexdigest()
relative = doc.parent.name + "/" + doc.name
index = doc.parent.parent / "review-run.index"
lines = index.read_text(encoding="utf-8").splitlines() if index.exists() else []
record = {
    "argv": argv,
    "isolated": sys.flags.isolated,
    "relative": relative,
    "sha256": digest,
    "document": data.decode("utf-8"),
    "indexed": any(line.split("\t")[:2] == [digest, relative] for line in lines),
    "ledger_db": os.environ.get("LEDGER_DB"),
}
with (stub / "calls.jsonl").open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(record) + "\n")
config = json.loads((stub / "stub.json").read_text(encoding="utf-8")) if (stub / "stub.json").exists() else {}
action = config.get("action")
if action == "sleep":
    time.sleep(float(config.get("seconds", 60)))
elif action == "terminate_parent":
    os.kill(os.getppid(), signal.SIGTERM)
    time.sleep(float(config.get("seconds", 20)))
elif action == "crash":
    raise RuntimeError("the stand-in writer crashed")
print(config.get("line", "ledger: written 7 {relative}").replace("{relative}", relative))
raise SystemExit(int(config.get("exit", 0)))
"""


def install_standin_writer(scripts: Path) -> Path:
    """Put the recording stand-in at `<scripts>/review_records.py`, beside a runner copy."""
    path = Path(scripts) / "review_records.py"
    path.write_text(STANDIN_WRITER, encoding="utf-8")
    path.chmod(0o755)
    return path


def standin_dir(tmp: Path, **config) -> Path:
    """A fresh stand-in folder under `tmp` holding `config` as its stub.json."""
    folder = Path(tmp) / "review-records-stub"
    folder.mkdir(exist_ok=True)
    (folder / "stub.json").write_text(json.dumps(config), encoding="utf-8")
    calls = folder / "calls.jsonl"
    if calls.exists():
        calls.unlink()
    return folder


def standin_calls(folder: Path) -> list:
    """The stand-in's recorded calls, in order."""
    calls = Path(folder) / "calls.jsonl"
    if not calls.exists():
        return []
    return [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]


FIXTURE = Path(__file__).resolve().parent / "fixtures" / "apply_reviewed_patch"
TARGET = "dot_claude/rules/harness-home.md"
# The files the reviewed-patch gate pins (review_receipts.PATCH_GATE), copied
# from this checkout: the apply refuses a head that lacks one.
GATE_PINS = (
    "scripts/check-layers.py",
    "scripts/tests/test_core_standards_names.py",
    ".github/scripts/check_skill_descriptions.py",
    ".github/scripts/check_agent_frontmatter.py",
    ".github/scripts/check_effort_pins.py",
)
GATE_LAYER_NAMES = ["skills", "job-host", "harness", "integrations", "jobs"]
GATE_SEEDED = {
    "skills/demo/SKILL.md": (
        "---\nname: demo\ndescription: A fixture skill the gate's description check reads.\n---\n\n"
        "# Demo\n\n```sh\nclaude -p --model haiku \"summarise\"\n```\n"
    ),
    "integrations/demo/README.md": "# A layer-3 component\n",
}


def gate_layers(extra: dict | None = None) -> str:
    """A layers.json the layer checker passes on a seeded fixture, plus `extra` entries."""
    layers = {
        "scripts": {"level": 2, "name": "harness"},
        "skills/_lib": {"level": 2, "name": "harness"},
        "skills/_lib/standards": {"level": 2, "name": "harness", "core": True},
        "skills/demo": {"level": 2, "name": "skills"},
        "integrations/demo": {"level": 3, "name": "integrations"},
    }
    layers.update(extra or {})
    return json.dumps({"version": 1, "names": GATE_LAYER_NAMES, "layers": layers, "allow": []}, indent=2) + "\n"


def seed_gate(repo: Path) -> None:
    """Give a fixture repo (before its first commit) what the patched-tree gate reads.

    The pinned checkers, copied from this checkout, a layers.json that maps
    them, a core standards folder holding the three files its names test
    requires, each plain text, a skill whose one headless invocation pins its
    model (the effort-pin check needs one), and a layer-3 integration.
    """
    for name, text in GATE_SEEDED.items():
        (Path(repo) / name).parent.mkdir(parents=True, exist_ok=True)
        (Path(repo) / name).write_text(text)
    for pin in GATE_PINS:
        (Path(repo) / pin).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / pin, Path(repo) / pin)
    (Path(repo) / "layers.json").write_text(gate_layers())
    standards = Path(repo) / "skills" / "_lib" / "standards"
    standards.mkdir(parents=True, exist_ok=True)
    for name in ("README.md", "security.md", "trust-ladder.md"):
        (standards / name).write_text("# A standard\n\nA generic rule, in plain words.\n")


URL = "https://github.com/example/repo/pull/7"
GIT = ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
       "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
BASE_OID = "c" * 40
# merge-pr.sh reads the pull request as the PR_STATE_QUERY response in
# state.json (both state reads) and its files as the COMPARE_FILES_JQ lines of
# files.json (both list reads), as scripts/tests/test_merge_pr.py's stub does.
GH_STUB = r"""#!/usr/bin/env python3
import json, os, re, sys
from pathlib import Path

root = Path(os.environ["MERGE_TEST_DIR"])
args = sys.argv[1:]
with (root / "gh.log").open("a") as handle:
    handle.write(json.dumps(args) + "\n")


def pull():
    return json.loads((root / "state.json").read_text())["data"]["repository"]["pullRequest"]


if args[:2] == ["api", "graphql"] and any("headRefName labels" in arg for arg in args):
    # merge-pr.sh's identity read: an ordinary branch with no labels, in
    # this repository, at the served head.
    print(json.dumps({"data": {"repository": {"pullRequest": {
        "headRefName": "roll/fixture", "labels": {"totalCount": 0, "nodes": []},
        "headRepository": {"nameWithOwner": "example/repo"}, "headRefOid": pull()["headRefOid"],
    }}}}))
    raise SystemExit(0)
# The direct path's run check: READY, one green pull_request run of this pull
# request's head branch after it, its one job, and this pull request alone on
# its head branch.
if args[:1] == ["api"] and any("/timeline?" in arg for arg in args):
    print(json.dumps([[{"event": "ready_for_review", "created_at": "2026-10-25T10:00:00Z"}]]))
    raise SystemExit(0)
if args[:1] == ["api"] and any("/actions/runs?" in arg for arg in args):
    print(json.dumps([{"workflow_runs": [{
        "id": 101, "name": "Fixture", "event": "pull_request", "head_sha": pull()["headRefOid"],
        "head_branch": "roll/fixture", "head_repository": {"full_name": "example/repo"},
        "repository": {"full_name": "example/repo"}, "created_at": "2026-10-25T10:01:00Z",
        "status": "completed", "conclusion": "success",
    }]}]))
    raise SystemExit(0)
if args[:1] == ["api"] and any(re.search(r"/actions/runs/[0-9]+/jobs\?", arg) for arg in args):
    print(json.dumps([{"jobs": [{"id": 201, "name": "test", "conclusion": "success"}]}]))
    raise SystemExit(0)
if args[:1] == ["api"] and any(re.match(r"repos/[^/]+/[^/]+/pulls\?", arg) for arg in args):
    print(json.dumps([[{"number": 7, "state": "open", "closed_at": None,
                        "head": {"ref": "roll/fixture", "repo": {"full_name": "example/repo"}}}]]))
    raise SystemExit(0)
if args[:2] == ["api", "graphql"]:
    sys.stdout.buffer.write((root / "state.json").read_bytes())
    raise SystemExit(0)
if len(args) == 2 and args[0] == "api" and re.fullmatch(r"repos/[^/]+/[^/]+/compare/[^.]+\.\.\.[0-9a-f]{40}", args[1]):
    # merge-pr.sh's base-tip check: the base branch's tip is in the head.
    print(json.dumps({"status": "ahead", "ahead_by": 1, "behind_by": 0, "total_commits": 1,
                      "base_commit": {"sha": "c" * 40}, "files": [], "commits": []}))
    raise SystemExit(0)
if args[:1] == ["api"]:
    # GitHub compares only the served base and head commits.
    pull = json.loads((root / "state.json").read_text())["data"]["repository"]["pullRequest"]
    compare = re.fullmatch(r"repos/[^/]+/[^/]+/compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})", args[-1])
    if compare is None or compare.groups() != (pull["baseRefOid"], pull["headRefOid"]):
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
        raise SystemExit(1)
    for pair in json.loads((root / "files.json").read_text()):
        print(json.dumps(pair))
    raise SystemExit(0)
if args[:2] == ["pr", "view"]:
    print(json.dumps({"state": "MERGED" if (root / "merged").exists() else "OPEN"}))
    raise SystemExit(0)
if args[:2] == ["pr", "merge"]:
    (root / "merged").write_text("1")
    raise SystemExit(0)
raise SystemExit(97)
"""
# Git for the gated commands: the URL's repository is MERGE_TEST_REPOSITORY
# when that is set, so the run check's exact fetch of the head reads the
# fixture repository. The real git's path is written into the stub, so a
# child with a scrubbed environment (the patched-tree gate's) still runs git.
GIT_STUB = r"""#!/usr/bin/env python3
import os, sys

repository = os.environ.get("MERGE_TEST_REPOSITORY")
args = [repository if repository and arg == "https://github.com/example/repo.git" else arg
        for arg in sys.argv[1:]]
real = {real!r}
os.execv(real, [real, *args])
"""
# The fixture head's workflow: push-only, so the pull request's paths select
# none and the run check needs one bound, green post-READY run.
FIXTURE_WORKFLOW = (
    "name: Fixture\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
    "    steps: [{run: 'true'}]\n"
)


def git(repo: Path, *args: str) -> str:
    environ = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(
        [*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True, env=environ
    ).stdout


def index_line(store: Path, path: Path, data: bytes) -> str:
    """The line `scripts/review run` appends to its store's index for a receipt."""
    doc = json.loads(data)
    fields = [
        hashlib.sha256(data).hexdigest(),
        path.relative_to(store).as_posix(),
        *(str(doc.get(key, "-")) for key in ("reviewed_head", "lane", "round", "pr", "reviewed_patch_sha256")),
    ]
    return "\t".join(fields) + "\n"


def refusal(result: subprocess.CompletedProcess, command: str) -> str:
    """The reason after `<command>: refused: ` on stderr, or the whole stderr when there is none."""
    marker = f"{command}: refused: "
    for line in result.stderr.splitlines():
        if line.startswith(marker):
            return line[len(marker):]
    return result.stderr


class Boundary:
    """The gated apply, run from a scratch copy, against stores laid out as the runner lays them out.

    `<tmp>/wave` is a seat scratch whose lane-roots.tsv names a worktree under
    it. `<tmp>/wave/rv/row` is a review scratch: `receipts/` (the runner's
    store), `tmp/`, the Claude lane's probe directory, and the lane settings
    the real `scripts/review` renders. `<tmp>/repo` is the apply target, and a
    gh stub reports its head as the pull request's. Every forged store holds
    a complete, indexed receipt pair on that head naming the patch, so it
    would pass the apply but for the rule a test names.
    """

    def __init__(self, tmp: Path, repo_files: dict | None = None, source: Path = SOURCE):
        self.tmp = Path(os.path.realpath(tmp))
        self.scripts = make(self.tmp, source, records=True)
        env(self.tmp)
        self.state = self.tmp / "gh-state"
        self.state.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "gh").write_text(GH_STUB)
        (self.bin / "gh").chmod(0o755)
        (self.bin / "git").write_text(GIT_STUB.replace("{real!r}", repr(shutil.which("git"))))
        (self.bin / "git").chmod(0o755)
        self.repo = self.tmp / "repo"
        shutil.copytree(FIXTURE / "dot_claude", self.repo / "dot_claude")
        (self.repo / ".github" / "workflows").mkdir(parents=True)
        (self.repo / ".github" / "workflows" / "fixture.yml").write_text(FIXTURE_WORKFLOW)
        for name, text in (repo_files or {}).items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        seed_gate(self.repo)
        git(self.repo, "init", "-q")
        # The apply target is the pull request's repository, which URL names.
        git(self.repo, "remote", "add", "origin", "https://github.com/example/repo.git")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "fixture")
        self.head = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.head)
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        # The pull request is the patch's one docs-tier file, on the default branch.
        files = [[TARGET, None]]
        (self.state / "state.json").write_text(json.dumps({"data": {"repository": {
            "defaultBranchRef": {"name": "main"},
            "pullRequest": {
                "headRefOid": self.head, "baseRefName": "main", "baseRefOid": BASE_OID, "state": "OPEN",
                "isDraft": False, "body": "ok", "changedFiles": len(files),
            },
        }}}))
        (self.state / "files.json").write_text(json.dumps(files))
        self.patch = self.tmp / "patches" / "harness-home.patch"
        self.patch.parent.mkdir()
        shutil.copyfile(FIXTURE / "harness-home.patch", self.patch)
        self.digest = hashlib.sha256(self.patch.read_bytes()).hexdigest()
        self.original = (self.repo / TARGET).read_bytes()
        self.wave = self.tmp / "wave"
        (self.wave / "wt" / "row").mkdir(parents=True)
        (self.wave / "lane-roots.tsv").write_text(
            "path\trepo\tbranch\tcreated_at\n"
            f"{self.wave / 'wt' / 'row'}\t{self.repo}\troll-x/row\t2026-10-22T00:00:00Z\n"
        )
        self.row = self.wave / "rv" / "row"
        self.store = self.new_store(self.row / "receipts")
        self.row_tmp = mkdir_private(self.row / "tmp")
        self.probes = self.row / "handback" / "pr-7-claude-empirical-r1" / "probes"
        self.probes.mkdir(parents=True)
        self.render_settings(self.row)
        self.authority = None

    def render_settings(self, scratch: Path) -> Path:
        """The Claude review lane's settings, as the real `scripts/review` renders them beside its store."""
        copy = self.tmp / "review-copy"
        copy.mkdir(exist_ok=True)
        shutil.copy2(SOURCE / "review", copy / "review")
        document = runpy.run_path(str(copy / "review"))["settings_document"](
            self.repo,
            scratch / "handback" / "pr-7-claude-empirical-r1" / "probes",
            scratch / "handback" / "pr-7-claude-empirical-r1" / "mutate",
            scratch / "tmp",
            scratch / "receipts",
            scratch / "neutral",
        )
        path = scratch / "pr-7-claude-empirical-r1.settings.json"
        path.write_text(json.dumps(document, indent=2))
        return path

    @staticmethod
    def new_store(path: Path) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, 0o755)
        (path / "review-run.index").write_text("")
        return path

    def receipt(self, lane: str, model: str, **change) -> dict:
        doc = recordable_receipt(lane, self.head, self.digest)
        doc.update(change)
        return doc

    def write(self, store: Path, name: str, doc: dict, index: bool = True) -> Path:
        path = store / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(doc).encode("utf-8")
        path.write_bytes(data)
        write_reviewed_patch(path, self.patch.read_bytes())
        if index:
            with (store / "review-run.index").open("a", encoding="utf-8") as handle:
                handle.write(index_line(store, path, data))
        return path

    def claude(self, store: Path, **change) -> Path:
        return self.write(store, "pr-7-claude-empirical-r1/review-run.json",
                          self.receipt("claude-empirical", "claude-opus-5-5", **change))

    def sol(self, store: Path, index: bool = True, **change) -> Path:
        return self.write(store, "pr-7-sol-r1/review-run.json",
                          self.receipt("sol", "gpt-5.6-sol", **change), index=index)

    def forge(self, store: Path) -> Path:
        """A complete, indexed receipt pair on the head, in a new or existing store."""
        self.new_store(store)
        self.claude(store)
        self.sol(store)
        return store

    def environ(self, **overrides) -> dict:
        overrides.setdefault("MERGE_TEST_REPOSITORY", self.repo)
        return env(self.tmp, PATH=f"{self.bin}:{os.environ['PATH']}", MERGE_TEST_DIR=self.state, **overrides)

    def apply(self, store, environ: dict | None = None, patch=None, worktree=None,
              url: str = URL) -> subprocess.CompletedProcess:
        argv = [str(patch or self.patch), str(worktree or self.repo),
                "--receipts", str(store), "--pr", url]
        child_env = environ if environ is not None else self.environ()
        if self.authority is not None:
            return self.authority.run(self.scripts, argv, environ=child_env)
        return subprocess.run(
            ["bash", str(self.scripts / "apply-reviewed-patch.sh"), *argv],
            env=child_env, capture_output=True, text=True,
        )

    def unchanged(self) -> bool:
        return (self.repo / TARGET).read_bytes() == self.original and git(
            self.repo, "status", "--porcelain", "--untracked-files=no"
        ) == ""

    def refused_by_apply(self, store, name: str, detail: str | None = None,
                         environ: dict | None = None) -> str:
        """Run the apply on `store`; it refuses with `name`, changing nothing."""
        applied = self.apply(store, environ)
        reason = refusal(applied, "apply-reviewed-patch")
        assert applied.returncode == 2, (applied.returncode, applied.stdout, applied.stderr)
        assert reason.startswith(name + ":"), reason
        if detail is not None:
            assert detail in reason, reason
        assert self.unchanged()
        return reason

    def accepted_by_apply(self, store, environ: dict | None = None) -> None:
        """Run the apply on `store`: the patch applies."""
        self.authority = ApplyAuthority(self.tmp / "apply-authority")
        self.authority.publish_store(Path(os.path.realpath(store)))
        before = self.authority.fixture.events()
        applied = self.apply(store, environ)
        assert applied.returncode == 0, (applied.returncode, applied.stdout, applied.stderr)
        assert (self.repo / TARGET).read_bytes() != self.original
        assert self.authority.fixture.events() == before, "apply must not write authority"
        assert git(self.repo, "rev-parse", "HEAD").strip() == self.head
