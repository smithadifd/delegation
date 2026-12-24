#!/usr/bin/env python3
"""waste-audit.py: count gate firings that could not change what merged.

A gate firing is waste when the risk its purpose names was absent at the
moment it fired and the work it forced could not change what merged. This
script REPORTS. It changes no gate and writes no ledger, pull request, ticket
or gate file. It makes no model calls: it is stdlib only and runs `git` and
`gh` as subprocesses with timeouts, so its token cost is about 0. The one
write it can make is `--refute`, which appends one line to the exceptions
file (append-only, never rewritten).

A firing it cannot classify is `unknown`, never folded into either side: a
`git` or `gh` read that fails marks that flag `unknown`, and the summary line
counts the unknowns. An input that does not exist prints `n/a (log absent)`
for the signals that need it, never a zero.

Scopes

  --scope seat --scratch <dir>    one seat's scratch: `receipts/` (the same
                                  store `efficiency_line.py` reads), the
                                  seat's refused-removal list and
                                  `cleanup.log`, plus the global logs below
                                  narrowed to the pull requests the seat's
                                  receipts name.
  --scope week --since <date>     every receipt store under `--root` (default
                                  the home directory's `work` subdirectory) whose receipts were written since
                                  the date, plus the global logs since the
                                  date. The weekly job and the per-gate table
                                  complete this scope.
  --rounds-tsv <file>             dry run over a checked-in round summary (the
                                  shape, patch-id and merge-tree results per
                                  round): prints the same W-A and W-B counts
                                  without reading git.

Signals, each keyed by `(owner/repo, pr, head)` and printed with its predicate
inputs (shas, tree oids, patch-ids, porcelain output, reasons, timestamps):

Repository attribution: a receipt's repository is its `repository` field
(WA-1), else the PR URL in the `attribution.json` the runner writes beside the
store (`<scratch>/pr-<n>-<lane>-r<k>.attribution.json`, `target`). Its local
checkout is a `--repo` clone, a clone or lane worktree named in the
`lane-roots.tsv` beside the store, or this toolkit checkout, each attributed by
its origin remote. A round whose repository has no checkout prints
`unknown (no checkout)` for W-A, W-B and W-L, never 0; a receipt whose
repository cannot be named and whose head no clone holds is
`unknown (repository unresolved)`, and the seat scope never matches a refusal
to it by bare PR number.

  W-A   update-merge round: a receipt and its previous round of the same lane
        exist; tree(head) != tree(prev); parents(head) == [prev, M]; the PR
        patch-id (`git diff M...<x> | git patch-id --stable`) is equal at head
        and prev; and the merge is conflict-free (tree(head) equals
        `git merge-tree --write-tree prev M`). A finding in the round inside
        the PR's files negates the flag; a finding outside them is tagged
        `main-code` and the flag stands. The count by shape alone is printed
        beside the exact count.
  W-B   empty-commit round: tree(head) == tree(prev) and head != prev.
  W-C1  identical-reason retry: a refusal of one `(repo, pr, head)` that
        repeats the identical reason of any earlier refusal still within 15
        minutes, with byte-equal reason-specific inputs; a differing input
        makes it `not waste`, a missing one makes it `unknown`. Each retry is
        one event, so N identical refusals are N-1 retries.
  W-C2  one finding per run: a `harden_without_hardening_line` refusal of
        one `(repo, pr, head)` naming a different `<path>:<line>` from any
        earlier one still within 15 minutes.
  W-E1  CI rerun of a registered flake: each attempt k > 1 of a run on any
        reviewed head whose attempt k-1 failing test ids are all in
        `scripts/ci/known-flakes.tsv`. An unregistered failing test is
        `unknown (unregistered flake?)`.
  W-F   cleanup refusal on a clean merged tree: a refused removal whose
        `git status --porcelain` is empty and whose HEAD is on a remote branch
        or is the head of a merged pull request. `design-*/local` branches are
        reported as `local-only commits, owner policy`.
  W-H   mechanical over-cap grant: a review.grant-cite event or standing
        per-pull-request round grant on a W-A or W-B round, keyed by its head.
        Reads the admitted ledger in a child process, never the PR body.
        The ledger is --ledger-db, else $LEDGER_DB. An absent or unreadable
        ledger is unknown. Rounds with no ledger evidence are not audited:
        pre-cut-over body grants cannot be reconstructed from live state.
  W-L   forced update round on a repository with no workflow file at the
        head. The forcing evidence read is a merge-pr condition (e) refusal
        (`unrelated_update_refused: e`, or `condition: e`) for that
        `(repo, pr, head)` in the fallback or refusal log. The runner's
        `--force-update-round` flag is recorded nowhere today (not in the
        receipt, not in a log), so an update round on a no-workflow head with
        no such refusal is `unknown (no forcing evidence recorded)`.

H-debt (week scope only): the open `-H` hardening tickets in the harness
roadmaps (`--roadmaps`, else the harness root's `roadmaps/`), printed as
`H-debt: open <n>, oldest <d> days, by file <roadmap>=<n>, ...`. The week is
flagged `H-debt ALARM` when the oldest known ticket is seven days old or more
or twenty are open; a ticket's age counts from its roadmap file's date suffix
and is unknown (never zero) without one. `--as-of YYYY-MM-DD` sets the day ages
count to (default today); a roadmap dated after it has an unknown age. The
count is by roadmap file, not by repository. The grammar is in
`scripts/hardening_debt.py`. No roadmaps, or a roadmaps directory or file that
cannot be read, prints `H-debt: n/a (...)`, never zero.

Exceptions: `--refute SIGNAL KEY REASON --who WHO` appends
`signal<TAB>key<TAB>reason<TAB>date<TAB>who` to the exceptions file (default
`.claude/logs/waste-audit/exceptions.tsv` under the reader's home directory). A flag whose signal and key are
listed moves out of the counts and prints under "exceptions applied" on every
later run.

Exit 0 when the report printed (unknowns included); 2 on a usage error or an
unreadable required input.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

GIT_TIMEOUT_SECONDS = 30.0
GH_TIMEOUT_SECONDS = 30.0
WINDOW_SECONDS = 15 * 60
LINE_PREFIX = "waste:"
SIGNALS = ("W-A", "W-B", "W-C1", "W-C2", "W-E1", "W-F", "W-H", "W-L")
SIGNAL_TITLES = {
    "W-A": "update-merge round",
    "W-B": "empty-commit round",
    "W-C1": "identical-reason retry",
    "W-C2": "one finding per run",
    "W-E1": "CI rerun of a registered flake",
    "W-F": "cleanup refusal on a clean merged tree",
    "W-H": "mechanical over-cap grant",
    "W-L": "forced update round with no workflow file",
}
WASTE = "waste"
NOT_WASTE = "not waste"
UNKNOWN = "unknown"
NA_ABSENT = "n/a (log absent)"

RECEIPTS_DIR = "receipts"
RECEIPT_NAME = "review-run.json"
# Hand-written refused-removal list a seat keeps in its scratch, one
# `git -C <repo> worktree remove <path>` line per refusal.
REFUSED_LIST_NAME = "refused-worktrees.txt"
# WA-1 change L4: roll-land and worktree-sweep refusals with their reasons.
CLEANUP_LOG_NAME = "cleanup.log"
# Written by the lane launcher beside a review store: one row per lane
# worktree, `path<TAB>repo<TAB>branch<TAB>created_at` (`repo` is its clone).
LANE_ROOTS_NAME = "lane-roots.tsv"
ATTRIBUTION_SUFFIX = ".attribution.json"
NO_CHECKOUT = "no checkout"
UNRESOLVED = "repository unresolved"
ROUND_SIGNALS = ("W-A", "W-B", "W-L")
CONDITION_E = "unrelated_update_refused: e"
DESIGN_LOCAL_BRANCH = "design-*/local"
WORKFLOW_DIR = ".github/workflows"
HARDEN_REASON = "harden_without_hardening_line"


OID = re.compile(r"\A[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
PR_URL = re.compile(r"github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/pull/(\d+)")
REMOTE_SLUG = re.compile(r"(?:github\.com[:/])([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?\Z")
HARDEN_SITE = re.compile(re.escape(HARDEN_REASON) + r":\s+\S+\s+(\S+:\d+)")
FAILED_TEST = re.compile(r"\bFAILED\s+(\S+)")
REMOVE_LINE = re.compile(r"worktree\s+remove\s+(?:--?[A-Za-z-]+\s+)*(?:\"([^\"]+)\"|'([^']+)'|(\S+))")
REFUSED_LINE = re.compile(r"^refused\s+(/\S+):\s*(.*)$")


def home() -> Path:
    return Path(os.environ.get("HOME") or os.path.expanduser("~"))


def default_fallback_log() -> Path:
    """merge-pr.sh's unrelated-update fallback log (exists today)."""
    value = os.environ.get("MERGE_PR_FALLBACK_LOG")
    return Path(value) if value else home() / ".local/state/merge-pr/unrelated-fallback.jsonl"


def default_refusal_log() -> Path:
    """WA-1 change L1: every merge-pr refusal, `$MERGE_PR_REFUSAL_LOG`."""
    value = os.environ.get("MERGE_PR_REFUSAL_LOG")
    return Path(value) if value else home() / ".local/state/merge-pr/refusals.jsonl"


def default_exceptions() -> Path:
    return home() / ".claude/logs/waste-audit/exceptions.tsv"


def default_known_flakes() -> Path:
    """WA-8: the known-flake register in this toolkit checkout."""
    return Path(__file__).resolve().parent / "ci" / "known-flakes.tsv"


def default_ledger_db() -> str | None:
    """The ledger W-H's column reads: `$LEDGER_DB`, as `scripts/ledger` resolves it."""
    return os.environ.get("LEDGER_DB") or None


# ---------------------------------------------------------------------------
# Subprocess readers: a failure raises ReadFailed, which marks a flag unknown
# ---------------------------------------------------------------------------


class ReadFailed(Exception):
    """A git or gh read failed; the flag that needed it is `unknown`."""


def _quiet_env(extra: dict | None = None) -> dict:
    env = dict(os.environ)
    env.update({"LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1",
                "GIT_OPTIONAL_LOCKS": "0", "NO_COLOR": "1"})
    if extra:
        env.update(extra)
    return env


def git(cwd: str, *args: str, data: bytes | None = None, env: dict | None = None,
        ok_codes: tuple[int, ...] = (0,)) -> tuple[int, bytes]:
    argv = ["git", "-C", cwd, "-c", "core.hooksPath=/dev/null", *args]
    try:
        result = subprocess.run(
            argv, input=data, capture_output=True, timeout=GIT_TIMEOUT_SECONDS,
            env=_quiet_env(env), check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadFailed("git %s: %s" % (args[0], type(exc).__name__)) from exc
    if result.returncode not in ok_codes:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ReadFailed("git %s exited %d%s" % (
            args[0], result.returncode, (": " + detail[-1]) if detail else ""))
    return result.returncode, result.stdout


def git_line(cwd: str, *args: str) -> str:
    return git(cwd, *args)[1].decode("utf-8", "replace").strip()


def gh_json(*args: str):
    argv = ["gh", *args]
    try:
        result = subprocess.run(
            argv, capture_output=True, timeout=GH_TIMEOUT_SECONDS,
            env=_quiet_env(), check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadFailed("gh %s: %s" % (args[0] if args else "", type(exc).__name__)) from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ReadFailed("gh %s exited %d%s" % (
            " ".join(args[:2]), result.returncode, (": " + detail[-1]) if detail else ""))
    try:
        return json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ReadFailed("gh %s returned unparseable JSON" % " ".join(args[:2])) from exc


def gh_text(*args: str) -> str:
    argv = ["gh", *args]
    try:
        result = subprocess.run(
            argv, capture_output=True, timeout=GH_TIMEOUT_SECONDS,
            env=_quiet_env(), check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadFailed("gh %s: %s" % (args[0] if args else "", type(exc).__name__)) from exc
    if result.returncode != 0:
        raise ReadFailed("gh %s exited %d" % (" ".join(args[:2]), result.returncode))
    return result.stdout.decode("utf-8", "replace")


def slug_of_remote(url: str) -> str | None:
    match = REMOTE_SLUG.search(url.strip())
    return match.group(1) if match else None


# ---------------------------------------------------------------------------
# Repositories: where a receipt's head can be read
# ---------------------------------------------------------------------------


@dataclass
class Repo:
    slug: str
    path: str


class RepoIndex:
    """Local clones the audit may read, by `owner/repo`.

    A receipt names its repository in `repository` (WA-1); an older receipt
    does not, so its head is looked up in each known clone in turn. A head no
    clone holds is `unknown (head not in any local clone)`, never guessed.
    """

    def __init__(self, repos: list[Repo]):
        self.repos = []
        seen = set()
        for repo in repos:
            real = os.path.realpath(repo.path)
            if real not in seen:
                seen.add(real)
                self.repos.append(repo)
        self._has: dict[tuple[str, str], bool] = {}

    def has_commit(self, repo: Repo, oid: str) -> bool:
        key = (repo.path, oid)
        if key not in self._has:
            try:
                code, _ = git(repo.path, "cat-file", "-e", oid + "^{commit}", ok_codes=(0, 1, 128))
                self._has[key] = code == 0
            except ReadFailed:
                self._has[key] = False
        return self._has[key]

    def locate(self, slug: str | None, oids: list[str]) -> Repo | None:
        candidates = [r for r in self.repos if slug is None or r.slug == slug]
        for repo in candidates:
            if all(self.has_commit(repo, oid) for oid in oids):
                return repo
        return None

    def has_slug(self, slug: str) -> bool:
        return any(r.slug == slug for r in self.repos)


def lane_root_repos(directory: Path) -> list[Repo]:
    """The clones and lane worktrees a `lane-roots.tsv` names, by origin.

    A path that is gone, or whose origin cannot be read, is skipped: it adds
    no checkout, so the rounds that need it stay `unknown (no checkout)`.
    """
    table = directory / LANE_ROOTS_NAME
    if not table.is_file():
        return []
    out = []
    try:
        rows = table.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for row in rows[1:]:
        cols = row.split("\t")
        for path in (cols[1] if len(cols) > 1 else "", cols[0]):
            if not path or not os.path.isdir(path):
                continue
            try:
                slug = slug_of_remote(git_line(path, "remote", "get-url", "origin"))
            except ReadFailed:
                slug = None
            if slug:
                out.append(Repo(slug, path))
    return out


def attribution_slug(receipt_path: Path, pr: int) -> str | None:
    """The repository in the runner's `attribution.json` for this receipt.

    The runner writes `<scratch>/<receipt dir name>.attribution.json` with the
    PR URL as `target`; a URL naming another PR number is ignored.
    """
    path = receipt_path.parent.parent.parent / (receipt_path.parent.name + ATTRIBUTION_SUFFIX)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    target = doc.get("target") if isinstance(doc, dict) else None
    match = PR_URL.search(target) if isinstance(target, str) else None
    if match is None or int(match.group(2)) != pr:
        return None
    return match.group(1)


def default_repos() -> list[Repo]:
    """This toolkit checkout, attributed by its origin remote."""
    root = Path(__file__).resolve().parent.parent
    try:
        slug = slug_of_remote(git_line(str(root), "remote", "get-url", "origin"))
    except ReadFailed:
        slug = None
    return [Repo(slug, str(root))] if slug else []


def parse_repo_flag(value: str) -> Repo:
    slug, sep, path = value.partition("=")
    if not sep or "/" not in slug or not path:
        raise argparse.ArgumentTypeError("--repo takes owner/repo=<local clone path>")
    return Repo(slug, os.path.abspath(os.path.expanduser(path)))


# ---------------------------------------------------------------------------
# Flags and the report
# ---------------------------------------------------------------------------


def key_of(repo: str | None, pr, head: str | None) -> str:
    return "%s#%s@%s" % (repo or "?", pr if pr is not None else "?", head or "?")


@dataclass
class Flag:
    signal: str
    key: str
    verdict: str
    detail: str
    inputs: list[str] = field(default_factory=list)
    tag: str | None = None
    lane: str | None = None
    round: int | None = None
    # What tells two events of one key apart: the refusal's timestamp, the
    # run id and attempt. Three identical retries are three events.
    at: str | None = None

    def ident(self) -> tuple:
        return (self.signal, self.key, self.lane, self.round, self.at, self.detail)


@dataclass
class Report:
    scope: str
    flags: list[Flag] = field(default_factory=list)
    absent: dict[str, str] = field(default_factory=dict)
    inputs: list[str] = field(default_factory=list)
    shape_counts: dict[str, int] = field(default_factory=dict)
    exceptions_applied: list[tuple[Flag, list[str]]] = field(default_factory=list)
    exceptions_on_file: int = 0
    # The week scope's H-debt lines (see `hardening_debt.py`); empty elsewhere.
    h_debt: list[str] = field(default_factory=list)

    def add(self, flag: Flag) -> None:
        if all(existing.ident() != flag.ident() for existing in self.flags):
            self.flags.append(flag)

    def count(self, signal: str, verdict: str) -> int:
        return sum(1 for f in self.flags if f.signal == signal and f.verdict == verdict)

    def unknowns(self) -> int:
        return sum(1 for f in self.flags if f.verdict == UNKNOWN)

    def summary(self) -> str:
        parts = []
        for signal in SIGNALS:
            if signal in self.absent:
                parts.append("%s %s" % (signal, self.absent[signal]))
                continue
            text = "%s %d" % (signal, self.count(signal, WASTE))
            # A signal with unknown firings never reads as a bare count.
            notes = []
            if signal == "W-A":
                notes.append("by shape %d" % self.shape_counts.get("W-A", 0))
            unknown = self.count(signal, UNKNOWN)
            if unknown:
                notes.append("%d unknown" % unknown)
            if notes:
                text += " (%s)" % "; ".join(notes)
            parts.append(text)
        return "%s %s; unknown %d; exceptions applied %d" % (
            LINE_PREFIX, ", ".join(parts), self.unknowns(), len(self.exceptions_applied))

    def render(self) -> str:
        lines = [self.summary(), "scope: %s" % self.scope, "inputs:"]
        lines += ["  " + item for item in self.inputs] or ["  (none)"]
        for signal in SIGNALS:
            lines.append("%s %s" % (signal, SIGNAL_TITLES[signal]))
            if signal in self.absent:
                lines.append("  " + self.absent[signal])
                continue
            flags = [f for f in self.flags if f.signal == signal]
            if not flags:
                lines.append("  (no firings)")
            for flag in flags:
                lines.append("  " + _flag_line(flag))
                lines += ["    " + item for item in flag.inputs]
        lines.append("unknown:")
        unknown = [f for f in self.flags if f.verdict == UNKNOWN]
        lines += ["  %s %s" % (f.signal, _flag_line(f)) for f in unknown] or ["  (none)"]
        lines.append("exceptions applied:")
        for flag, entry in self.exceptions_applied:
            lines.append("  %s %s: %s (%s, %s)" % (flag.signal, flag.key, entry[2], entry[3], entry[4]))
        if not self.exceptions_applied:
            lines.append("  (none)")
        lines.append("  exceptions on file: %d" % self.exceptions_on_file)
        lines += self.h_debt
        return "\n".join(lines) + "\n"


def _flag_line(flag: Flag) -> str:
    where = flag.key
    if flag.lane is not None:
        where += " lane=%s" % flag.lane
    if flag.round is not None:
        where += " r%d" % flag.round
    tag = " [%s]" % flag.tag if flag.tag else ""
    return "%s %s: %s%s" % (flag.verdict, where, flag.detail, tag)


# ---------------------------------------------------------------------------
# Receipts and the round signals (W-A, W-B, W-L)
# ---------------------------------------------------------------------------


@dataclass
class Receipt:
    store: str
    path: str
    pr: int
    lane: str
    round: int
    head: str
    doc: dict
    mtime: float
    # `owner/repo` from the receipt's `repository` field or its attribution;
    # None when neither names it.
    slug: str | None = None


def receipt_slug(path: Path, doc: dict, pr: int) -> str | None:
    value = doc.get("repository")
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", value):
        return value
    return attribution_slug(path, pr)


def load_receipts(store: Path, since: float | None = None, until: float | None = None
                  ) -> tuple[list[Receipt], int]:
    """Every parseable receipt in one store, and the count it could not parse."""
    receipts: list[Receipt] = []
    bad = 0
    for path in sorted(store.glob("*/" + RECEIPT_NAME)):
        try:
            mtime = path.stat().st_mtime
            if since is not None and mtime < since:
                continue
            if until is not None and mtime >= until:
                continue
            doc = json.loads(path.read_text(encoding="utf-8"))
            pr, lane, number, head = doc["pr"], doc["lane"], doc["round"], doc["reviewed_head"]
            if (not isinstance(pr, int) or isinstance(pr, bool) or not isinstance(lane, str)
                    or not isinstance(number, int) or isinstance(number, bool)
                    or not isinstance(head, str) or OID.match(head) is None):
                raise ValueError("receipt fields")
        except (OSError, ValueError, KeyError, TypeError):
            bad += 1
            continue
        receipts.append(Receipt(str(store), str(path), pr, lane, number, head, doc, mtime,
                                receipt_slug(path, doc, pr)))
    return receipts, bad


def chains(receipts: list[Receipt]) -> list[list[Receipt]]:
    """Rounds of one lane for one PR in one store, ordered by round.

    A store names each receipt `pr-<n>-<lane>-r<k>`, so one store cannot hold
    one lane's rounds of two repositories' PR <n>; a chain whose receipts name
    two repositories is reported unresolved in audit_rounds.
    """
    grouped: dict[tuple, list[Receipt]] = {}
    for receipt in receipts:
        grouped.setdefault((receipt.store, receipt.pr, receipt.lane), []).append(receipt)
    out = []
    for key in sorted(grouped, key=lambda k: tuple(str(x) for x in k)):
        out.append(sorted(grouped[key], key=lambda r: r.round))
    return out


def wa_verdict(patch_head: str, patch_prev: str, merge: str, findings: str
               ) -> tuple[str, str, str | None]:
    """W-A's verdict from the predicate results; one pure decision for the
    live audit and the fixture dry run.

    `merge` is `clean`, `conflict`, `differs` (the merge commit's tree is not
    merge-tree's) or `unknown`; `findings` is `none`,
    `in_pr`, `main_code` or `unknown`; a patch-id is `unknown` when it could
    not be read.
    """
    if UNKNOWN in (patch_head, patch_prev):
        return UNKNOWN, "patch-id unreadable", None
    if patch_head != patch_prev:
        return NOT_WASTE, "the PR patch-id changed", None
    if merge == "conflict":
        return NOT_WASTE, "the update merge resolved a conflict", None
    if merge == "differs":
        return NOT_WASTE, "the merge's tree differs from merge-tree's (edited merge)", None
    if merge != "clean":
        return UNKNOWN, "merge-tree unreadable", None
    if findings == "in_pr":
        return NOT_WASTE, "a finding lies inside the PR's files", None
    if findings == "unknown":
        return UNKNOWN, "findings unreadable (receipt has no findings list)", None
    tag = "main-code" if findings == "main_code" else None
    return WASTE, "same PR patch, conflict-free update merge", tag


def patch_id(cwd: str, base: str, tip: str) -> str:
    """`git diff <base>...<tip> | git patch-id --stable`; `(empty)` for no diff."""
    _, diff = git(cwd, "diff", "--no-ext-diff", "--no-textconv", "--binary",
                  "%s...%s" % (base, tip))
    if not diff.strip():
        return "(empty)"
    _, out = git(cwd, "patch-id", "--stable", data=diff)
    fields = out.decode("ascii", "replace").split()
    if not fields or re.fullmatch(r"[0-9a-f]{40,64}", fields[0]) is None:
        raise ReadFailed("git patch-id returned no id")
    return fields[0]


def merge_tree(cwd: str, first: str, second: str) -> tuple[str, str | None]:
    """(`clean` | `conflict`, the tree merge-tree wrote).

    merge-tree --write-tree writes objects, so it runs against a temporary
    object directory with the clone's own objects as an alternate: the
    audited clone is never written.
    """
    objects = git_line(cwd, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    with tempfile.TemporaryDirectory(prefix="waste-audit-objects-") as scratch:
        env = {"GIT_OBJECT_DIRECTORY": scratch, "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects}
        code, out = git(cwd, "merge-tree", "--write-tree", first, second, env=env,
                        ok_codes=(0, 1))
    tree = out.decode("ascii", "replace").splitlines()[0].strip() if out.strip() else None
    if code == 1:
        return "conflict", tree
    if tree is None or OID.match(tree) is None:
        raise ReadFailed("git merge-tree returned no tree")
    return "clean", tree


def pr_files(cwd: str, base: str, tip: str) -> set[str]:
    _, out = git(cwd, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z",
                 "%s...%s" % (base, tip))
    return {name for name in out.decode("utf-8", "replace").split("\0") if name}


def findings_status(doc: dict, files: set[str]) -> tuple[str, list[str]]:
    """`none`, `in_pr`, `main_code` or `unknown`, and the finding sites."""
    findings = doc.get("findings")
    if findings is None and "severity_rubric" not in doc and doc.get("open_bugs") == 0:
        # A receipt from before the severity rubric lists no findings; its only
        # recorded finding kind is the BUG count, and zero means none.
        return "none", ["(pre-rubric receipt: open_bugs=0)"]
    if not isinstance(findings, list):
        return "unknown", []
    sites, inside, outside = [], False, False
    for finding in findings:
        if isinstance(finding, dict) and finding.get("cell_reason") == "minor-note":
            # A Minor note read as a nit (review_receipts.MINOR_NOTE_REASON)
            # never decides whether a round was waste; a block note is read
            # like any other block entry.
            continue
        path = finding.get("file") if isinstance(finding, dict) else None
        if not isinstance(path, str) or not path:
            return "unknown", sites + ["(finding without a file)"]
        sites.append("%s:%s" % (path, finding.get("line")))
        if path in files:
            inside = True
        else:
            outside = True
    if inside:
        return "in_pr", sites
    return ("main_code" if outside else "none"), sites


def has_workflow(cwd: str, head: str) -> tuple[bool, list[str]]:
    _, out = git(cwd, "ls-tree", "-r", "--name-only", head, "--", WORKFLOW_DIR)
    names = [n for n in out.decode("utf-8", "replace").splitlines()
             if n.endswith((".yml", ".yaml"))]
    return bool(names), names


@dataclass
class Rounds:
    """What audit_rounds hands W-H: per (repo, pr), per round, the heads.

    `mechanical` holds the W-A-waste and W-B rounds with their signals;
    `unresolved` holds the rounds whose shape could not be read.
    """
    mechanical: dict = field(default_factory=dict)
    unresolved: dict = field(default_factory=dict)

    def mark(self, slug: str | None, pr: int, number: int, head: str, signal: str) -> None:
        self.mechanical.setdefault((slug, pr), {}).setdefault(number, {}).setdefault(
            head, set()).add(signal)

    def mark_unresolved(self, slug: str | None, pr: int, number: int, head: str, why: str) -> None:
        self.unresolved.setdefault((slug, pr), {}).setdefault(number, {})[head] = why


def audit_rounds(report: Report, receipts: list[Receipt], repos: RepoIndex,
                 forcing: dict | None = None) -> Rounds:
    """W-A, W-B and W-L over the receipt chains; the rounds W-H needs.

    `forcing` maps `(repo, pr, head)` to the refusal records that forced an
    update round there (W-L), or is None when no refusal log was readable.
    """
    rounds = Rounds()
    for chain in chains(receipts):
        for prev, cur in zip(chain, chain[1:]):
            if cur.head == prev.head:
                continue  # a restamp of the same head: no new commit, not a signal here
            named = {r.slug for r in (prev, cur) if r.slug}
            inputs = ["head=%s prev=%s" % (cur.head, prev.head)]
            if len(named) > 1:
                why = "%s (receipts name %s)" % (UNRESOLVED, ", ".join(sorted(named)))
                _round_unknown(report, rounds, None, cur, why, inputs)
                continue
            slug = next(iter(named), None)
            repo = repos.locate(slug, [cur.head, prev.head])
            if repo is None:
                if slug is None:
                    why = "%s: head not in any local clone" % UNRESOLVED
                elif not repos.has_slug(slug):
                    why = "%s for %s" % (NO_CHECKOUT, slug)
                else:
                    why = "round shape unreadable: head not in the %s checkout" % slug
                _round_unknown(report, rounds, slug, cur, why, inputs)
                continue
            key = key_of(slug or repo.slug, cur.pr, cur.head)
            _audit_pair(report, repo, prev, cur, key, rounds, forcing)
    return rounds


def _round_unknown(report: Report, rounds: Rounds, slug: str | None, cur: Receipt, why: str,
                   inputs: list[str]) -> None:
    """A round whose shape cannot be read is unknown for every round signal,
    so W-B and W-L never read 0 beside an unreadable W-A."""
    key = key_of(slug, cur.pr, cur.head)
    for signal in ROUND_SIGNALS:
        report.add(Flag(signal, key, UNKNOWN, why, list(inputs), lane=cur.lane, round=cur.round))
    rounds.mark_unresolved(slug, cur.pr, cur.round, cur.head, why)


def _audit_pair(report: Report, repo: Repo, prev: Receipt, cur: Receipt, key: str,
                rounds: Rounds, forcing: dict | None) -> None:
    cwd = repo.path
    try:
        tree_head = git_line(cwd, "rev-parse", cur.head + "^{tree}")
        tree_prev = git_line(cwd, "rev-parse", prev.head + "^{tree}")
        parents = git_line(cwd, "rev-list", "--parents", "-n", "1", cur.head).split()[1:]
    except ReadFailed as exc:
        report.add(Flag("W-A", key, UNKNOWN, str(exc), lane=cur.lane, round=cur.round))
        return
    base_inputs = ["head=%s prev=%s" % (cur.head, prev.head),
                   "tree(head)=%s tree(prev)=%s" % (tree_head, tree_prev),
                   "parents(head)=%s" % (",".join(parents) or "(root)")]
    if tree_head == tree_prev:
        report.add(Flag("W-B", key, WASTE, "tree equals the previous reviewed head's",
                        base_inputs, lane=cur.lane, round=cur.round))
        rounds.mark(repo.slug, cur.pr, cur.round, cur.head, "W-B")
        return
    update_shape = len(parents) == 2 and parents[0] == prev.head
    if update_shape:
        report.shape_counts["W-A"] = report.shape_counts.get("W-A", 0) + 1
        flag = _wa_flag(cwd, prev, cur, key, parents[1], tree_head, base_inputs)
        report.add(flag)
        if flag.verdict == WASTE:
            rounds.mark(repo.slug, cur.pr, cur.round, cur.head, "W-A")
    if update_shape or cur.doc.get("uncounted_reason") == "update_branch_only":
        try:
            present, names = has_workflow(cwd, cur.head)
        except ReadFailed as exc:
            report.add(Flag("W-L", key, UNKNOWN, str(exc), lane=cur.lane, round=cur.round))
            return
        if not present:
            report.add(_wl_flag(key, repo.slug, cur, forcing))


def _wl_flag(key: str, slug: str, cur: Receipt, forcing: dict | None) -> Flag:
    """W-L needs recorded forcing evidence: a condition (e) refusal of this
    head. `--force-update-round` is recorded nowhere, so no record is unknown."""
    inputs = ["head=%s ls-tree %s: (empty)" % (cur.head, WORKFLOW_DIR)]
    if forcing is None:
        return Flag("W-L", key, UNKNOWN, "no forcing evidence readable (fallback and refusal logs absent)",
                    inputs, lane=cur.lane, round=cur.round)
    records = forcing.get((slug, cur.pr, cur.head), [])
    if not records:
        return Flag("W-L", key, UNKNOWN,
                    "no forcing evidence recorded (no condition (e) refusal of this head)",
                    inputs, lane=cur.lane, round=cur.round)
    inputs += ["forced by %s %s: %s" % (r.source, r.time.isoformat(), r.reason[:120]) for r in records]
    return Flag("W-L", key, WASTE, "forced update round; no %s/*.yml at the head" % WORKFLOW_DIR,
                inputs, lane=cur.lane, round=cur.round)


def _wa_flag(cwd: str, prev: Receipt, cur: Receipt, key: str, merged: str, tree_head: str,
             inputs: list[str]) -> Flag:
    inputs = inputs + ["M=%s" % merged]
    try:
        patch_head = patch_id(cwd, merged, cur.head)
        patch_prev = patch_id(cwd, merged, prev.head)
        inputs.append("patch-id(M...head)=%s patch-id(M...prev)=%s" % (patch_head, patch_prev))
        merge, written = merge_tree(cwd, prev.head, merged)
        if merge == "clean" and written != tree_head:
            merge = "differs"
        inputs.append("merge-tree(prev, M)=%s (%s)" % (written, merge))
        files = pr_files(cwd, merged, cur.head)
    except ReadFailed as exc:
        return Flag("W-A", key, UNKNOWN, str(exc), inputs, lane=cur.lane, round=cur.round)
    status, sites = findings_status(cur.doc, files)
    inputs.append("findings=%s%s" % (status, (" " + ", ".join(sites)) if sites else ""))
    verdict, detail, tag = wa_verdict(patch_head, patch_prev, merge, status)
    return Flag("W-A", key, verdict, detail, inputs, tag=tag, lane=cur.lane, round=cur.round)


# ---------------------------------------------------------------------------
# W-H: ledger cites and scoped grants on mechanical rounds
# ---------------------------------------------------------------------------


class GrantLedger:
    """One child-process snapshot; unreadable is unknown, never waste or clean."""

    def __init__(self, path: str | None):
        self.path = os.path.expanduser(path) if path else None
        self._snapshot = None
        self._problem = None

    def evidence(self, repo: str, pr: int, number: int) -> tuple[list[str], str | None]:
        if self._snapshot is None and self._problem is None:
            path = Path(__file__).resolve().parents[1] / "skills" / "orchestrate" / "grant_records.py"
            try:
                spec = importlib.util.spec_from_file_location("waste_grant_records", path)
                client = importlib.util.module_from_spec(spec)
                previous = sys.dont_write_bytecode
                sys.dont_write_bytecode = True
                try:
                    spec.loader.exec_module(client)
                finally:
                    sys.dont_write_bytecode = previous
                self._snapshot = client.request("audit", database=self.path or "")
            except Exception as exc:
                self._problem = " ".join(str(exc).split()) or type(exc).__name__
        if self._problem is not None:
            return [], self._problem
        evidence = [
            f"review.grant-cite event={cite['event']} grant={cite['grant_id']} "
            f"deciding_event={cite['grant_event_id']}"
            for cite in self._snapshot["cites"]
            if (cite.get("repo"), cite.get("pr"), cite.get("round")) == (repo.casefold(), pr, number)
        ]
        for grant in self._snapshot["grants"]:
            match = re.fullmatch(
                r"grant:review-round:([a-z0-9_.-]+/[a-z0-9_.-]+)#([1-9][0-9]*):r([1-9][0-9]*)",
                grant["grant_id"],
            )
            if match and (match[1], int(match[2])) == (repo.casefold(), pr) and int(match[3]) >= number > 3:
                evidence.append(f"{grant['grant_id']} deciding_event={grant['deciding_event_id']}")
        return evidence, None


def audit_grants(report: Report, rounds: Rounds, ledger: GrantLedger | None = None) -> None:
    """W-H never reaches GitHub; pre-cut-over history is explicitly not audited."""
    ledger = ledger or GrantLedger(None)
    prs = set(rounds.mechanical) | set(rounds.unresolved)
    for slug, pr in sorted(prs, key=lambda k: (str(k[0]), k[1])):
        mechanical = rounds.mechanical.get((slug, pr), {})
        unresolved = rounds.unresolved.get((slug, pr), {})
        candidates = sorted({(n, h) for n, heads in mechanical.items() for h in heads}
                            | {(n, h) for n, heads in unresolved.items() for h in heads})
        for number, head in candidates:
            if not slug:
                report.add(Flag("W-H", key_of(slug, pr, head), UNKNOWN, UNRESOLVED, round=number))
                continue
            if number <= 3:
                continue
            evidence, problem = ledger.evidence(slug, pr, number) if slug else ([], UNRESOLVED)
            if problem or not evidence:
                report.add(Flag("W-H", key_of(slug, pr, head), UNKNOWN,
                                problem or "not audited (no ledger grant evidence; pre-cut-over history)",
                                round=number))
            elif head in mechanical.get(number, {}):
                signals = mechanical[number][head]
                report.add(Flag("W-H", key_of(slug, pr, head), WASTE,
                                "ledger grant for a %s round" % "/".join(sorted(signals)),
                                evidence, round=number))
            else:
                report.add(Flag("W-H", key_of(slug, pr, head), UNKNOWN,
                                "ledger grant for a round whose shape is unknown (%s)" % unresolved[number][head],
                                evidence, round=number))


# ---------------------------------------------------------------------------
# W-C1 and W-C2: merge-pr refusals
# ---------------------------------------------------------------------------


@dataclass
class Refusal:
    time: dt.datetime
    repo: str | None
    pr: int | None
    head: str | None
    reason: str
    record: dict
    source: str


def _parse_time(value) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def load_refusals(path: Path, source: str) -> tuple[list[Refusal], int]:
    out, bad = [], 0
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if not isinstance(record, dict) or record.get("outcome") in ("accepted", "merged"):
                continue
            when, reason = _parse_time(record.get("time")), record.get("reason")
            if when is None or not isinstance(reason, str):
                bad += 1
                continue
            repo, pr = record.get("repo"), record.get("pr")
            if isinstance(pr, str):
                match = PR_URL.search(pr)
                if match:
                    repo, pr = repo or match.group(1), int(match.group(2))
                elif pr.isdigit():
                    pr = int(pr)
            if not isinstance(pr, int):
                pr = None
            out.append(Refusal(when, repo if isinstance(repo, str) else None, pr,
                               record.get("head") if isinstance(record.get("head"), str) else None,
                               reason, record, source))
    return out, bad


def reason_inputs(reason: str) -> tuple[str, ...] | None:
    """The record keys whose bytes must match for a retry to be waste, by reason."""
    if reason.startswith("base_not_in_head"):
        return ("base_oid",)
    if reason.startswith("unrelated_update_refused: e"):
        return ("runs",)
    if reason.startswith(("receipt_", HARDEN_REASON, "open_bug")):
        return ("body_sha256", "index_sha256")
    return None


def within_window(first: dt.datetime, second: dt.datetime) -> bool:
    return abs((second - first).total_seconds()) <= WINDOW_SECONDS


def _canon(value) -> str:
    if isinstance(value, list):
        value = sorted(json.dumps(v, sort_keys=True) for v in value)
    return json.dumps(value, sort_keys=True)


def event_identity(refusal: Refusal) -> tuple:
    """What proves two records are one event: a shared `event_id` when the log
    carries one, else the whole record, value for value."""
    event_id = refusal.record.get("event_id")
    if isinstance(event_id, str) and event_id:
        return ("event_id", event_id)
    return ("record", json.dumps(refusal.record, sort_keys=True))


def unique_refusals(refusals: list[Refusal]) -> list[Refusal]:
    """Every record of one log is its own event, even when two share a second
    or every byte. A copy in another log collapses only when its identity is
    proven (`event_identity`): per identity, the log holding the most copies
    gives the count, so the same refusal written to both logs is one refusal,
    never a retry of itself."""
    by_identity: dict[tuple, dict[str, list[int]]] = {}
    for index, refusal in enumerate(refusals):
        by_identity.setdefault(event_identity(refusal), {}).setdefault(refusal.source, []).append(index)
    keep: set[int] = set()
    for per_source in by_identity.values():
        keep.update(max(per_source.values(), key=len))
    return [refusal for index, refusal in enumerate(refusals) if index in keep]


def audit_refusals(report: Report, refusals: list[Refusal]) -> None:
    """Compare each refusal with every earlier one of its key still within
    the window, so a refusal between two identical retries hides nothing."""
    groups: dict[tuple, list[Refusal]] = {}
    for refusal in unique_refusals(refusals):
        groups.setdefault((refusal.repo, refusal.pr, refusal.head), []).append(refusal)
    for (repo, pr, head), items in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        items.sort(key=lambda r: r.time)
        key = key_of(repo, pr, head)
        for index, cur in enumerate(items):
            earlier = [e for e in items[:index] if within_window(e.time, cur.time)]
            same = [e for e in earlier if e.reason == cur.reason]
            if same:
                report.add(_wc1(key, same, cur))
            if cur.reason.startswith(HARDEN_REASON):
                other = [e for e in earlier
                         if e.reason != cur.reason and e.reason.startswith(HARDEN_REASON)]
                if other:
                    flag = _wc2(key, other, cur)
                    if flag is not None:
                        report.add(flag)


def _stamps(first: Refusal, second: Refusal) -> str:
    return "%s -> %s" % (first.time.isoformat(), second.time.isoformat())


def _wc1(key: str, earlier: list[Refusal], cur: Refusal) -> Flag:
    """`cur` is one retry: waste when it repeats any earlier refusal in the
    window byte for byte, else unknown when an input is missing, else not
    waste. The nearest earlier refusal is compared first."""
    verdicts = [_wc1_pair(key, first, cur) for first in reversed(earlier)]
    for wanted in (WASTE, UNKNOWN, NOT_WASTE):
        for flag in verdicts:
            if flag.verdict == wanted:
                return flag
    raise AssertionError("unreachable: no earlier refusal")


def _wc1_pair(key: str, first: Refusal, second: Refusal) -> Flag:
    at = second.time.isoformat()
    inputs = [_stamps(first, second), "reason=%s" % first.reason[:160]]
    names = reason_inputs(first.reason)
    if names is None:
        return Flag("W-C1", key, UNKNOWN, "no reason-specific inputs defined for this reason", inputs, at=at)
    for name in names:
        if name not in first.record or name not in second.record:
            return Flag("W-C1", key, UNKNOWN, "input absent: %s" % name, inputs, at=at)
        a, b = _canon(first.record[name]), _canon(second.record[name])
        inputs.append("%s: %s / %s" % (name, a[:80], b[:80]))
        if a != b:
            return Flag("W-C1", key, NOT_WASTE, "%s changed between the runs" % name, inputs, at=at)
    return Flag("W-C1", key, WASTE, "identical reason and inputs", inputs, at=at)


def _wc2(key: str, earlier: list[Refusal], cur: Refusal) -> Flag | None:
    """`cur` names a different `<path>:<line>` from an earlier Hardening
    refusal in the window: waste. Only the same site everywhere is no firing."""
    at = cur.time.isoformat()
    site = HARDEN_SITE.search(cur.reason)
    missing = None
    for first in reversed(earlier):
        prior = HARDEN_SITE.search(first.reason)
        if site is None or prior is None:
            missing = missing or first
            continue
        if prior.group(1) != site.group(1):
            return Flag("W-C2", key, WASTE, "one missing Hardening line per run",
                        [_stamps(first, cur), "%s then %s" % (prior.group(1), site.group(1))], at=at)
    if missing is not None:
        return Flag("W-C2", key, UNKNOWN, "no <path>:<line> in the reason", [_stamps(missing, cur)], at=at)
    return None


# ---------------------------------------------------------------------------
# W-E1: CI reruns of registered flakes
# ---------------------------------------------------------------------------


def load_known_flakes(path: Path) -> tuple[dict[str, str], int]:
    """{node id: ticket}; an entry without a ticket is invalid and skipped."""
    flakes, invalid = {}, 0
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if number == 0 or not line.strip() or line.startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) < 2 or not cols[0].strip() or not cols[1].strip():
            invalid += 1
            continue
        flakes[cols[0].strip()] = cols[1].strip()
    return flakes, invalid


def audit_flakes(report: Report, heads: set[tuple], flakes: dict[str, str]) -> None:
    """Every distinct reviewed `(repo, pr, head)`, every rerun attempt."""
    for slug, pr, head in sorted(heads, key=lambda k: (str(k[0]), k[1], k[2])):
        key = key_of(slug, pr, head)
        if not slug:
            report.add(Flag("W-E1", key, UNKNOWN, "%s; runs not read" % UNRESOLVED))
            continue
        try:
            runs = gh_json("api", "repos/%s/actions/runs?head_sha=%s&per_page=100" % (slug, head))
            runs = runs.get("workflow_runs", []) if isinstance(runs, dict) else []
        except ReadFailed as exc:
            report.add(Flag("W-E1", key, UNKNOWN, str(exc)))
            continue
        for run in runs:
            if not isinstance(run, dict) or not isinstance(run.get("run_attempt"), int):
                continue
            jobs: dict[int, list] = {}
            for attempt in range(2, run["run_attempt"] + 1):
                report.add(_flake_flag(slug, key, run, attempt, flakes, jobs))


def _attempt_jobs(slug: str, run_id, attempt: int, cache: dict) -> list:
    if attempt not in cache:
        doc = gh_json("api", "repos/%s/actions/runs/%s/attempts/%d/jobs?per_page=100" % (slug, run_id, attempt))
        cache[attempt] = [j for j in (doc.get("jobs", []) if isinstance(doc, dict) else [])
                          if isinstance(j, dict)]
    return cache[attempt]


def _flake_flag(slug: str, key: str, run: dict, attempt: int, flakes: dict[str, str],
                cache: dict) -> Flag:
    """Rerun `attempt` of one run: waste when every test that failed in the
    attempt before it is a registered flake."""
    run_id = run.get("id")
    prior = attempt - 1
    at = "run=%s attempt=%d" % (run_id, attempt)
    inputs = ["run=%s attempt=%d of %s conclusion=%s" % (
        run_id, attempt, run.get("run_attempt"), run.get("conclusion"))]
    try:
        failed = [j for j in _attempt_jobs(slug, run_id, prior, cache) if j.get("conclusion") == "failure"]
        ids: list[str] = []
        for job in failed:
            log = gh_text("api", "repos/%s/actions/jobs/%s/logs" % (slug, job.get("id")))
            ids += FAILED_TEST.findall(log)
        if attempt == run["run_attempt"]:
            passed = run.get("conclusion") == "success"
        else:
            passed = not any(j.get("conclusion") == "failure"
                             for j in _attempt_jobs(slug, run_id, attempt, cache))
    except ReadFailed as exc:
        return Flag("W-E1", key, UNKNOWN, str(exc), inputs, at=at)
    ids = sorted(set(ids))
    inputs.append("attempt-%d failing tests: %s" % (prior, ", ".join(ids) or "(none parsed)"))
    if not failed or not ids:
        return Flag("W-E1", key, UNKNOWN, "no failing test ids in attempt %d" % prior, inputs, at=at)
    unregistered = [i for i in ids if i not in flakes]
    if unregistered:
        if passed:
            return Flag("W-E1", key, UNKNOWN, "unregistered flake? %s" % ", ".join(unregistered), inputs, at=at)
        return Flag("W-E1", key, NOT_WASTE, "rerun did not pass", inputs, at=at)
    tickets = sorted({flakes[i] for i in ids})
    return Flag("W-E1", key, WASTE, "rerun of registered flake(s) %s" % ", ".join(tickets), inputs, at=at)


# ---------------------------------------------------------------------------
# W-F: cleanup refusals on clean, merged or pushed trees
# ---------------------------------------------------------------------------


def refused_paths(path: Path) -> list[tuple[str, str]]:
    """(worktree path, reason text) from a hand-written list or cleanup.log."""
    out = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("{"):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            target = record.get("path") if isinstance(record, dict) else None
            reason = str(record.get("reason", "")) if isinstance(record, dict) else ""
            if isinstance(target, str) and "unsafe_worktree_remove" in reason:
                out.append((target, reason))
            continue
        refused = REFUSED_LINE.match(line)
        if refused:
            if "unsafe_worktree_remove" in refused.group(2):
                out.append((refused.group(1), refused.group(2)))
            continue
        match = REMOVE_LINE.search(line)
        if match:
            target = next(g for g in match.groups() if g)
            comment = line.split("#", 1)[1].strip() if "#" in line else ""
            out.append((target, comment))
    return out


def audit_cleanup(report: Report, entries: list[tuple[str, str]]) -> None:
    for target, reason in entries:
        report.add(_cleanup_flag(target, reason))


def _cleanup_flag(target: str, reason: str) -> Flag:
    inputs = ["path=%s" % target] + (["recorded: %s" % reason[:160]] if reason else [])
    if not os.path.isdir(target):
        return Flag("W-F", key_of(None, None, None) + " " + target, UNKNOWN,
                    "path absent (already removed?)", inputs)
    try:
        head = git_line(target, "rev-parse", "HEAD")
        slug = None
        try:
            slug = slug_of_remote(git_line(target, "remote", "get-url", "origin"))
        except ReadFailed:
            slug = None
        key = key_of(slug, None, head) + " " + target
        _, porcelain = git(target, "status", "--porcelain")
        porcelain_text = porcelain.decode("utf-8", "replace")
        inputs.append("status --porcelain: %s" % (porcelain_text.strip().replace("\n", " | ")[:160] or "(empty)"))
        if porcelain_text.strip():
            return Flag("W-F", key, NOT_WASTE, "tree is dirty", inputs)
        _, branch = git(target, "symbolic-ref", "--short", "-q", "HEAD", ok_codes=(0, 1))
        branch_name = branch.decode("utf-8", "replace").strip()
        inputs.append("branch=%s HEAD=%s" % (branch_name or "(detached)", head))
        if branch_name and fnmatch.fnmatchcase(branch_name, DESIGN_LOCAL_BRANCH):
            return Flag("W-F", key, NOT_WASTE, "local-only commits, owner policy", inputs)
        remotes = git_line(target, "branch", "-r", "--contains", head)
        inputs.append("branch -r --contains HEAD: %s" % (remotes.replace("\n", ",") or "(none)"))
        if remotes:
            return Flag("W-F", key, WASTE, "clean tree; HEAD is on a remote branch", inputs)
    except ReadFailed as exc:
        return Flag("W-F", key_of(None, None, None) + " " + target, UNKNOWN, str(exc), inputs)
    if not slug:
        return Flag("W-F", key, UNKNOWN, "origin unknown; merged PRs not read", inputs)
    try:
        prs = gh_json("pr", "list", "--repo", slug, "--state", "merged", "--search", head,
                      "--json", "number,headRefOid")
    except ReadFailed as exc:
        return Flag("W-F", key, UNKNOWN, str(exc), inputs)
    merged = [p for p in prs if isinstance(p, dict) and p.get("headRefOid") == head] \
        if isinstance(prs, list) else []
    if merged:
        inputs.append("merged PR(s) with headRefOid=HEAD: %s" % ", ".join("#%s" % p.get("number") for p in merged))
        return Flag("W-F", key, WASTE, "clean tree; HEAD is a merged PR's head", inputs)
    return Flag("W-F", key, NOT_WASTE, "HEAD is on no remote and heads no merged PR", inputs)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


def load_exceptions(path: Path) -> list[list[str]]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        cols = line.split("\t")
        if len(cols) >= 5 and cols[0] in SIGNALS:
            out.append(cols[:5])
    return out


def apply_exceptions(report: Report, entries: list[list[str]]) -> None:
    report.exceptions_on_file = len(entries)
    index = {(e[0], e[1]): e for e in entries}
    kept = []
    for flag in report.flags:
        entry = index.get((flag.signal, flag.key))
        if entry is not None and flag.verdict == WASTE:
            report.exceptions_applied.append((flag, entry))
        else:
            kept.append(flag)
    report.flags = kept


def refute(path: Path, signal: str, key: str, reason: str, who: str) -> None:
    for name, value in (("key", key), ("reason", reason), ("who", who)):
        if not value or any(c in value for c in "\t\r\n"):
            raise ValueError("%s must be non-empty and free of tabs and newlines" % name)
    if signal not in SIGNALS:
        raise ValueError("signal must be one of %s" % ", ".join(SIGNALS))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\t".join((signal, key, reason, dt.date.today().isoformat(), who)) + "\n")


# ---------------------------------------------------------------------------
# Dry run over the checked-in round summary
# ---------------------------------------------------------------------------

ROUNDS_TSV_HEADER = ("repo", "pr", "lane", "round", "shape", "patch_id", "merge", "findings")


def dry_run(path: Path) -> Report:
    report = Report(scope="dry run %s" % path.name)
    lines = path.read_text(encoding="utf-8").splitlines()
    body = [line for line in lines if line and not line.startswith("#")]
    if not body or tuple(body[0].split("\t")) != ROUNDS_TSV_HEADER:
        raise ValueError("rounds TSV header must be: " + "\t".join(ROUNDS_TSV_HEADER))
    for line in body[1:]:
        repo, pr, lane, number, shape, patch, merge, findings = line.split("\t")
        key = key_of(repo, int(pr), None)
        if shape == "empty_commit":
            report.add(Flag("W-B", key, WASTE, "tree equals the previous reviewed head's",
                            lane=lane, round=int(number)))
        elif shape == "update_merge":
            report.shape_counts["W-A"] = report.shape_counts.get("W-A", 0) + 1
            # The summary holds the comparison, not the ids: equal ids compare
            # equal, `differs` compares unequal, `unknown` stays unknown.
            prev_id = {"equal": "id", "differs": "other-id"}.get(patch, UNKNOWN)
            verdict, detail, tag = wa_verdict("id", prev_id, merge, findings)
            report.add(Flag("W-A", key, verdict, detail, tag=tag, lane=lane, round=int(number)))
        else:
            raise ValueError("unknown shape %r" % shape)
    for signal in ("W-C1", "W-C2", "W-E1", "W-F", "W-H", "W-L"):
        report.absent[signal] = "n/a (not in the round summary)"
    report.inputs.append("round summary: %d rows" % (len(body) - 1))
    report.inputs.append("W-A conflict-free: %d of %d by shape (conflict %d, merge-tree unknown %d)" % (
        sum(1 for line in body[1:] if line.split("\t")[4] == "update_merge" and line.split("\t")[6] == "clean"),
        report.shape_counts.get("W-A", 0),
        sum(1 for line in body[1:] if line.split("\t")[4] == "update_merge" and line.split("\t")[6] == "conflict"),
        sum(1 for line in body[1:] if line.split("\t")[4] == "update_merge" and line.split("\t")[6] == "unknown"),
    ))
    return report


# ---------------------------------------------------------------------------
# The two scopes
# ---------------------------------------------------------------------------


def _since_epoch(value: str) -> float:
    return dt.datetime.combine(dt.date.fromisoformat(value), dt.time()).timestamp()


def find_stores(roots: list[Path], max_depth: int = 6) -> list[Path]:
    stores = []
    for root in roots:
        base_depth = len(root.parts)
        for dirpath, dirnames, _files in os.walk(root):
            depth = len(Path(dirpath).parts) - base_depth
            dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules")]
            if depth >= max_depth:
                dirnames[:] = []
            if os.path.basename(dirpath) == RECEIPTS_DIR:
                stores.append(Path(dirpath))
                dirnames[:] = []
    return sorted(set(stores))


def resolve_slug(receipt: Receipt, repos: RepoIndex) -> str | None:
    """The receipt's repository: its own record, else the clone holding its head."""
    if receipt.slug:
        return receipt.slug
    located = repos.locate(None, [receipt.head])
    return located.slug if located else None


def forcing_records(refusals: list[Refusal]) -> dict:
    """(repo, pr, head) -> merge-pr condition (e) refusals: the recorded
    evidence that an update round was forced (W-L)."""
    out: dict[tuple, list[Refusal]] = {}
    for refusal in refusals:
        if refusal.reason.startswith(CONDITION_E) or refusal.record.get("condition") == "e":
            out.setdefault((refusal.repo, refusal.pr, refusal.head), []).append(refusal)
    return out


def seat_refusals(report: Report, refusals: list[Refusal], receipts: list[Receipt],
                  repos: RepoIndex) -> list[Refusal]:
    """The refusals of the seat's own PRs, matched by (repo, pr), never by a
    bare PR number. A refusal whose repository, or the seat receipt's, cannot
    be named would match by number only: its firings print as
    `unknown (repository unresolved)`."""
    resolved, unresolved_numbers = set(), set()
    for receipt in receipts:
        slug = resolve_slug(receipt, repos)
        if slug:
            resolved.add((slug, receipt.pr))
        else:
            unresolved_numbers.add(receipt.pr)
    numbers = {pr for _slug, pr in resolved} | unresolved_numbers
    matched, ambiguous = [], []
    for refusal in refusals:
        if refusal.repo is not None and (refusal.repo, refusal.pr) in resolved:
            matched.append(refusal)
        elif refusal.pr in numbers and (refusal.repo is None or refusal.pr in unresolved_numbers):
            ambiguous.append(refusal)
    if ambiguous:
        scratch = Report(scope="ambiguous")
        audit_refusals(scratch, ambiguous)
        for flag in scratch.flags:
            report.add(Flag(flag.signal, flag.key, UNKNOWN,
                            "%s (would be %s: %s)" % (UNRESOLVED, flag.verdict, flag.detail),
                            flag.inputs, at=flag.at))
    return matched


def build(args: argparse.Namespace) -> Report:
    since = _since_epoch(args.since) if args.since else None
    until = _since_epoch(args.until) if args.until else None
    if args.scope == "seat":
        scratch = Path(args.scratch)
        if not scratch.is_dir():
            raise ValueError("scratch is not a directory: %s" % scratch)
        report = Report(scope="seat %s" % scratch)
        stores = [scratch / RECEIPTS_DIR]
    else:
        report = Report(scope="week since %s%s" % (args.since, " until %s" % args.until if args.until else ""))
        stores = find_stores([Path(r) for r in (args.root or [str(home() / "work")])])
        scratch = None

    receipts: list[Receipt] = []
    bad = 0
    lane_roots: list[Repo] = []
    for store in stores:
        if store.is_dir():
            got, unparsed = load_receipts(store, since, until)
            receipts += got
            bad += unparsed
            if got:
                lane_roots += lane_root_repos(store.parent)
    if scratch is not None:
        lane_roots += lane_root_repos(scratch)
    repos = RepoIndex(list(args.repo or []) + lane_roots + default_repos())

    # The refusal logs, read before the rounds: W-L reads their condition (e)
    # refusals as forcing evidence, W-C1 and W-C2 read them as retries.
    refusals: list[Refusal] = []
    sources = 0
    for label, path in (("fallback log", Path(args.fallback_log)), ("refusal log", Path(args.refusal_log))):
        if path.is_file():
            got, unparsed = load_refusals(path, label)
            sources += 1
            report.inputs.append("%s: %s (%d refusals, %d unparseable)" % (label, path, len(got), unparsed))
            refusals += got
        else:
            report.inputs.append("%s: %s absent" % (label, path))
    forcing = forcing_records(refusals) if sources else None

    if receipts or any(s.is_dir() for s in stores):
        report.inputs.append("receipts: %d read, %d unparseable, %d store(s)" % (
            len(receipts), bad, sum(1 for s in stores if s.is_dir())))
        rounds = audit_rounds(report, receipts, repos, forcing)
        audit_grants(report, rounds, GrantLedger(args.ledger_db))
    else:
        for signal in ("W-A", "W-B", "W-H", "W-L"):
            report.absent[signal] = NA_ABSENT
        report.inputs.append("receipts: absent")
    report.inputs.append("local clones: %s" % (
        ", ".join("%s=%s" % (r.slug, r.path) for r in repos.repos) or "(none)"))
    report.shape_counts.setdefault("W-A", 0)

    if sources == 0:
        report.absent["W-C1"] = report.absent["W-C2"] = NA_ABSENT
    else:
        if args.scope == "seat":
            refusals = seat_refusals(report, refusals, receipts, repos)
        elif since is not None:
            refusals = [r for r in refusals if r.time.timestamp() >= since and
                        (until is None or r.time.timestamp() < until)]
        audit_refusals(report, refusals)

    flakes_path = Path(args.known_flakes)
    if flakes_path.is_file():
        flakes, invalid = load_known_flakes(flakes_path)
        report.inputs.append("known flakes: %s (%d entries, %d invalid)" % (flakes_path, len(flakes), invalid))
        heads = {(resolve_slug(receipt, repos), receipt.pr, receipt.head) for receipt in receipts}
        audit_flakes(report, heads, flakes)
    else:
        report.absent["W-E1"] = NA_ABSENT
        report.inputs.append("known flakes: %s absent" % flakes_path)

    lists = [Path(p) for p in (args.refused_list or [])]
    if scratch is not None:
        lists += [scratch / REFUSED_LIST_NAME, scratch / CLEANUP_LOG_NAME]
    present = [p for p in lists if p.is_file()]
    if present:
        entries = []
        for path in present:
            got = refused_paths(path)
            report.inputs.append("refused removals: %s (%d)" % (path, len(got)))
            entries += got
        audit_cleanup(report, entries)
    else:
        report.absent["W-F"] = NA_ABSENT

    apply_exceptions(report, load_exceptions(Path(args.exceptions)))
    if args.scope == "week":
        report.h_debt = h_debt_lines(args)
    return report


def h_debt_lines(args: argparse.Namespace) -> list[str]:
    """The week report's H-debt line, and its alarm line when one applies."""
    path = Path(__file__).resolve().parent / "hardening_debt.py"
    spec = importlib.util.spec_from_file_location("waste_audit_hardening_debt", path)
    if spec is None or spec.loader is None:
        return ["H-debt: n/a (cannot load %s)" % path]
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    directory, warning = module.resolve_roadmaps(getattr(args, "roadmaps", None))
    as_of = dt.date.fromisoformat(args.as_of) if getattr(args, "as_of", None) else dt.date.today()
    return module.debt_lines(directory, warning, as_of)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="waste-audit.py", description=__doc__.split("\n")[0])
    parser.add_argument("--scope", choices=("seat", "week"))
    parser.add_argument("--scratch", help="seat scratch dir (--scope seat)")
    parser.add_argument("--since", help="YYYY-MM-DD (--scope week)")
    parser.add_argument("--until", help="YYYY-MM-DD, exclusive (--scope week)")
    parser.add_argument("--root", action="append", help="where receipt stores live (week; default: the home directory's work subdirectory)")
    parser.add_argument("--repo", action="append", type=parse_repo_flag,
                        help="owner/repo=<local clone>; repeatable. Default: this toolkit checkout")
    parser.add_argument("--fallback-log", default=str(default_fallback_log()))
    parser.add_argument("--refusal-log", default=str(default_refusal_log()))
    parser.add_argument("--known-flakes", default=str(default_known_flakes()))
    parser.add_argument("--ledger-db", default=default_ledger_db(),
                        help="the ledger W-H's standing-grant column reads (default: $LEDGER_DB)")
    parser.add_argument("--exceptions", default=str(default_exceptions()),
                        help="exceptions TSV (default: .claude/logs/waste-audit/exceptions.tsv under the reader's home directory)")
    parser.add_argument("--refused-list", action="append",
                        help="a refused-removal list beyond the scratch's own; repeatable")
    parser.add_argument("--roadmaps", help="roadmaps directory the H-debt line reads (week; default: the harness root's)")
    parser.add_argument("--as-of", help="YYYY-MM-DD the H-debt ages count to (week; default today)")
    parser.add_argument("--rounds-tsv", help="dry run over a round summary TSV")
    parser.add_argument("--refute", nargs=3, metavar=("SIGNAL", "KEY", "REASON"),
                        help="append one exception line and exit")
    parser.add_argument("--who", help="who refuted the flag (with --refute)")
    args = parser.parse_args(argv)
    if args.refute:
        if not args.who:
            parser.error("--refute needs --who")
    elif args.rounds_tsv:
        pass
    elif args.scope == "seat" and not args.scratch:
        parser.error("--scope seat needs --scratch")
    elif args.scope == "week" and not args.since:
        parser.error("--scope week needs --since")
    elif args.scope is None:
        parser.error("give --scope, --rounds-tsv or --refute")
    for value in (args.since, args.until, args.as_of):
        if value:
            try:
                dt.date.fromisoformat(value)
            except ValueError:
                parser.error("dates are YYYY-MM-DD: %r" % value)
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.refute:
            refute(Path(args.exceptions), *args.refute, who=args.who)
            print("waste-audit: exception appended to %s" % args.exceptions)
            return 0
        report = dry_run(Path(args.rounds_tsv)) if args.rounds_tsv else build(args)
    except (OSError, ValueError) as exc:
        print("waste-audit: %s" % exc, file=sys.stderr)
        return 2
    sys.stdout.write(report.render())
    return 0


if __name__ == "__main__":
    sys.exit(main())
