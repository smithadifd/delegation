#!/usr/bin/env python3
"""The coupling gauge (CS1 / harness-reconstruction.md § 3 R0 row 1, "Addition
F" from the red-team record): counts literal, hardcoded harness-coupling
references per skill (skills/*/) and per agent (agents/*.md), publishes the
table, and fails when any per-skill/agent count RISES over its own baseline.

WHY THIS EXISTS
---------------
`harness-reconstruction.md` migrates the loop skills onto a resolved
`harness_root` (D1) so the same skills can run for a second person or on a
second machine. That migration is only real if the literal, hardcoded
references it is supposed to remove actually go away — and stay gone. This
script is the falsifier every reconstruction gate points at: the standing
line `literals: N0 -> N` is the number a reader checks to answer "are we
still coupled, and is it getting worse or better." A lint that only reports a
snapshot cannot catch a regression; this one remembers its own baseline and
turns red the moment ANY skill or agent's count goes up, not just the total
(a total can fall while one skill quietly gets worse and hides behind a
bigger win elsewhere).

THE COUNTING RULE (material — this is the contract, read it before editing
the regexes below)
-------------------
For every immediate subdirectory of `skills/` and every `agents/*.md` file,
every `.py`, `.sh`, `.md` and `.json` file underneath it (skills only; an
agent is a single file) is scanned as raw text (not parsed as source, not
limited to string literals — a substring match, same spirit as this
repository's other whole-tree lints) for four literal categories:

  * "foundry"       — any of four home-rooted forms (`~/foundry`,
                       `$HOME/foundry`, `${HOME}/foundry`, or the absolute
                       `/Users/andrew/foundry` — all word-bounded, fix-
                       forward F1: the shell-script form `$HOME/foundry` was
                       the gauge's own first blind spot, found live in
                       `jobs/portfolio-health/serotine-checkb.sh:47`), OR
                       one of the four bare subkey forms `foundry/roadmaps`,
                       `foundry/standards`, `foundry/decisions`,
                       `foundry/topics` when "foundry" is not glued to a
                       preceding word character (so `clownfoundry/roadmaps`
                       does not count, but `../foundry/roadmaps/x.md` does).
                       A compound literal like `~/foundry/roadmaps/x.md` (or
                       `$HOME/foundry/roadmaps/x.md`) counts ONCE: whichever
                       home-rooted alternative matches consumes the text
                       first, and Python's non-overlapping `re.finditer`
                       never re-visits the consumed text for the bare-subkey
                       alternative (D2, unchanged by the widening).
  * "herald"        — `~/.herald` or `~/herald` (word-bounded).
  * "memory_index"  — the memory-INDEX literal specifically: a
                       `~/.claude/projects` path segment that reaches all the
                       way to a `MEMORY.md` filename with no whitespace or
                       quote/backtick in between (e.g.
                       `~/.claude/projects/-Users-andrew/memory/MEMORY.md`).
                       A bare `~/.claude/projects` reference with no
                       `MEMORY.md` on the same literal does NOT count —
                       memory-gardener's entire job is to walk that root
                       generically for any project's memory dir, which is a
                       different (and legitimate) kind of reference than a
                       skill hardcoding the one foundry-owned index file's
                       path. This is a deliberate narrowing of the roadmap's
                       one-line description ("MEMORY.md under
                       ~/.claude/projects"); see the CS1 PR body's D-line.
  * "personal_home" — `/Users/<name>` paths in orchestrate reference files,
                       excluding the separately maintained card directory.
                       The category is zero for other files.

TESTS ARE COUNTED, BUT IN THEIR OWN COLUMN, NEVER BLENDED INTO THE GATED
TOTAL. A file is classified as "tests" (rather than "main") when any path
component between the skill/agent root and the file is literally `tests`, OR
the filename matches `test_*.py`, OR the filename matches `test-*.sh` — the
exact three forms the build brief names. Everything else is "main". Fixture
files legitimately assert against real foundry/herald/memory-index literals
(this gauge's own suite does exactly that), so a rise in the tests column
alone must never fail `--check` — only a rise in a skill or agent's MAIN
total does. The tests column exists so that fact is visible, not hidden.

CLI
---
  --baseline   Scan the tree and WRITE scripts/coupling-baseline.json (the
               nested per-skill/agent counts + the production-only "total").
               The FIRST run on a branch IS that branch's baseline — this
               script never invents or assumes a number. RE-BASELINE (F2):
               re-run `--baseline` after any rebase onto, or merge from, a
               `main` whose counts moved — including a DECREASE (another PR
               removing literals) — so `scripts/coupling-baseline.json`
               reflects the branch's true starting point rather than a
               stale, possibly-higher number that could silently permit a
               real rise to pass `--check`.
  --check      Scan the tree, read the existing baseline, and exit 1 the
               moment any skill or agent's MAIN total exceeds its baseline
               entry (a missing baseline entry is treated as 0, so a brand
               new skill with any coupling literal is a rise from zero).
               Prints `literals: N0 -> N` plus the per-skill/agent diff for
               every entry that rose. Exits 0 (still prints the count line)
               when nothing rose. Exits 2 if the baseline file is missing or
               unreadable — that is a setup failure, not a coupling finding,
               and must not be silently treated as "clean." Exits 2 also if
               zero tracked skills are found, if the git work tree or the
               index git reads is not the one that belongs to the scanned
               root (a stray GIT_DIR / GIT_WORK_TREE / GIT_INDEX_FILE in the
               environment), or if `git ls-files` fails inside a work tree.
  --table      Scan the tree, read the existing baseline, print the standing
               line plus the FULL per-skill/agent table (main + tests
               columns). Purely informational: never gates, always exits 0
               regardless of what the tree contains (combine with --check
               for a gating run). It exits 0 on a readable baseline and a
               clean scan, but still exits 2 on a setup failure: an
               unreadable baseline file, a skill name owned by both
               skills/ and integrations/, or zero tracked skills found.
  --baseline-path / --skills-root / --agents-root
               Override the three filesystem locations this script reads or
               writes. Defaulted relative to this file's own location so the
               tool works the same regardless of the caller's cwd (the CI
               job, the pre-commit hook, and this file's own test suite all
               call it from different working directories). Tests point
               these at a tmp_path fixture tree instead of the real repo —
               this is the seam the CS1 test suite exercises.

TRACKED FILES ONLY (inside a git work tree)
-------------------------------------------
When a scanned root sits inside a git work tree, only files git tracks are
counted, and a skill directory with no tracked file at all (for example a
local leftover holding only an ignored `__pycache__` or `tests` directory
after a skill moved) is not a skill: it is left out of the table, so it can
neither add counts nor collide with a same-named skill in the other root.
Each such directory is reported on its own line
(`coupling_gauge: ignored-only skill dir skipped (no tracked files): <path>`)
so the leftover is named, not silently swallowed. Outside a git work tree
(or when `git` is unavailable) every file on disk is counted, as before.

git is trusted for the tracked list only when BOTH the work tree and the index
it answers for are the scanned root's own: the top level git reports under the
caller's environment must equal the top level git reports for the same
directory with every repository-selecting variable (GIT_DIR, GIT_WORK_TREE,
GIT_COMMON_DIR, GIT_INDEX_FILE, GIT_OBJECT_DIRECTORY) removed, and the index
path git resolves (`git rev-parse --path-format=absolute --git-path index`)
must equal the one it resolves under that same cleaned environment. Any
difference (a foreign or stray GIT_DIR / GIT_WORK_TREE, or a standalone
GIT_INDEX_FILE naming some other index) refuses with exit 2; there is no
partial-overlap tolerance and no switch that skips either comparison.

Once the work tree is established, a failing `git ls-files` (non-zero exit, or
git cannot be run) is a setup error that refuses with exit 2; it is never read
as "count every file". Only "not inside a work tree, or git is unavailable
before that is known" falls back to counting every file.

Python 3 stdlib only. No network, no third-party imports; `git` is invoked
read-only (`git ls-files`) and its absence just disables the tracked filter.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent

DEFAULT_SKILLS_ROOT = REPO_ROOT / "skills"
DEFAULT_INTEGRATIONS_ROOT = REPO_ROOT / "integrations"
DEFAULT_JOBS_ROOT = REPO_ROOT / "jobs"
DEFAULT_LANES_ROOT = REPO_ROOT / "scripts" / "adapters"
DEFAULT_AGENTS_ROOT = REPO_ROOT / "agents"
DEFAULT_BASELINE_PATH = SCRIPT_DIR / "coupling-baseline.json"

COVERED_EXTENSIONS = {".py", ".sh", ".md", ".json"}

# --- SEAM A patterns -------------------------------------------------------
#
# Alternation order matters for the foundry pattern's non-overlap property
# (see the docstring above): every home-rooted form must be tried before the
# bare subkey forms so a compound literal consumes once, not twice — a
# starting position where a home-rooted form matches can never also start a
# bare-subkey match (they begin on different characters: `~`, `$`, or `/`
# vs `f`), so ordering among the four home-rooted alternatives themselves is
# not load-bearing; listed tilde-first only because it is the most common
# form measured in this repo.
_FOUNDRY_RE = re.compile(
    r"~/foundry\b"
    r"|\$\{HOME\}/foundry\b"
    r"|\$HOME/foundry\b"
    r"|/Users/andrew/foundry\b"
    r"|(?<![A-Za-z0-9_])foundry/(?:roadmaps|standards|decisions|topics)\b"
)
_HERALD_RE = re.compile(r"~/\.herald\b|~/herald\b")
_MEMORY_INDEX_RE = re.compile(r"~/\.claude/projects[^\s`'\"]*MEMORY\.md")
_PERSONAL_HOME_RE = re.compile(r"/Users/[A-Za-z0-9._-]+(?=/|\b)")

CATEGORIES = ("foundry", "herald", "memory_index", "personal_home")


class DuplicateSkillNameError(Exception):
    """A skill name is owned by more than one scanned root."""

    def __init__(self, duplicates: dict[str, tuple[Path, Path]]):
        self.duplicates = duplicates
        lines = ["coupling_gauge_duplicate_skill_name"]
        for name, paths in sorted(duplicates.items()):
            lines.append(f"  {name}")
            lines.extend(f"    {path}" for path in paths)
        super().__init__("\n".join(lines))


class TrackedPathMismatchError(Exception):
    """git's tracked list does not match the files on disk under a root: it
    answers for another work tree, or reads another index."""

    def __init__(self, root: Path, env_top, repo_top: Path, env_index=None, repo_index=None):
        self.root = root
        if env_top != repo_top:
            answers = env_top if env_top is not None else "no work tree"
            super().__init__(
                f"coupling_gauge: git tracked paths do not match the files under {root} "
                f"(git answers for work tree {answers}, but {root} belongs to work tree "
                f"{repo_top}; check GIT_DIR / GIT_WORK_TREE in the environment); "
                "refusing to scan"
            )
        else:
            reads = env_index if env_index is not None else "no index"
            super().__init__(
                f"coupling_gauge: git tracked paths do not match the files under {root} "
                f"(git reads index {reads}, but {root} belongs to index "
                f"{repo_index}; check GIT_INDEX_FILE in the environment); "
                "refusing to scan"
            )


class GitListFilesError(Exception):
    """git is running and the root is inside a work tree, but its tracked list
    could not be read; counting every file would hide the tracked/untracked
    split, so the scan is refused."""

    def __init__(self, root: Path, detail: str):
        self.root = root
        super().__init__(
            f"coupling_gauge: git ls-files failed under {root} ({detail}); "
            "refusing to scan"
        )


def count_literals(text: str) -> dict:
    """SEAM A. Pure function: raw text in, per-category literal counts out.

    Each category's matches are counted via `re.finditer`, which is
    non-overlapping by construction — this is what makes the compound
    `~/foundry/roadmaps/x.md` literal count once under the foundry category
    rather than twice (see the module docstring).
    """
    counts = {
        "foundry": len(_FOUNDRY_RE.findall(text)),
        "herald": len(_HERALD_RE.findall(text)),
        "memory_index": len(_MEMORY_INDEX_RE.findall(text)),
        "personal_home": 0,
    }
    counts["total"] = sum(counts[c] for c in CATEGORIES)
    return counts


# --- SEAM B ------------------------------------------------------------


def classify(rel_path: Path) -> str:
    """SEAM B. Pure function: a path relative to a skill/agent root in,
    "main" or "tests" out. The three forms named in the build brief: a
    `tests` path component anywhere in the relative path, a `test_*.py`
    filename, or a `test-*.sh` filename.
    """
    if "tests" in rel_path.parts[:-1]:
        return "tests"
    name = rel_path.name
    if name.startswith("test_") and name.endswith(".py"):
        return "tests"
    if name.startswith("test-") and name.endswith(".sh"):
        return "tests"
    return "main"


def _empty_bucket() -> dict:
    d = {c: 0 for c in CATEGORIES}
    d["total"] = 0
    return d


def _add(bucket: dict, counts: dict) -> None:
    for c in CATEGORIES:
        bucket[c] += counts[c]
    bucket["total"] += counts["total"]


# Variables that select which repository, work tree or index git answers for.
_GIT_REPO_SELECTORS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
)


def _git_toplevel(root: Path, env=None):
    """The resolved top level of the git work tree git reports for `root`
    (under `env`, default the caller's environment), or None when git reports
    none or is unavailable.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            check=False,
            env=env,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    top = proc.stdout.decode("utf-8", errors="replace").rstrip("\n")
    return Path(top).resolve() if top else None


def _git_index_path(root: Path, env=None):
    """The resolved path of the index git reads for `root` (under `env`,
    default the caller's environment), or None when git cannot say.
    """
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "rev-parse",
                "--path-format=absolute",
                "--git-path",
                "index",
            ],
            capture_output=True,
            check=False,
            env=env,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    path = proc.stdout.decode("utf-8", errors="replace").rstrip("\n")
    return Path(path).resolve() if path else None


def _tracked_files(root: Path):
    """Return the set of resolved paths git tracks under `root`, or None when
    `root` is not inside a git work tree (or git is unavailable), in which
    case callers count every file on disk.

    git is asked for the list only after BOTH its top level and the index it
    reads, under the caller's environment, equal those of the work tree that
    actually contains `root` (the same two questions with every
    repository-selecting variable removed). A foreign GIT_DIR / GIT_WORK_TREE
    or a standalone foreign GIT_INDEX_FILE therefore refuses with
    `TrackedPathMismatchError`; it is never reconciled by how many of its
    paths happen to exist on disk. Tracked paths are built from that verified
    top level. Once the work tree is established, a failing `git ls-files`
    refuses with `GitListFilesError` rather than meaning "count every file".
    """
    clean_env = {k: v for k, v in os.environ.items() if k not in _GIT_REPO_SELECTORS}
    repo_top = _git_toplevel(root, clean_env)
    if repo_top is None:
        return None
    env_top = _git_toplevel(root)
    if env_top != repo_top:
        raise TrackedPathMismatchError(root, env_top, repo_top)
    repo_index = _git_index_path(root, clean_env)
    if repo_index is None:
        raise GitListFilesError(root, "git could not resolve the index path")
    env_index = _git_index_path(root)
    if env_index != repo_index:
        raise TrackedPathMismatchError(root, env_top, repo_top, env_index, repo_index)
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--full-name"],
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise GitListFilesError(root, f"git could not be run: {exc}") from exc
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitListFilesError(
            root, f"exit {proc.returncode}: {stderr}" if stderr else f"exit {proc.returncode}"
        )
    return {
        repo_top / rel
        for rel in proc.stdout.decode("utf-8", errors="replace").split("\0")
        if rel
    }


def _is_tracked(path: Path, tracked) -> bool:
    return tracked is None or path.resolve() in tracked


def _scan_one_root(root: Path, single_file: bool, tracked=None) -> dict:
    """Walk `root` (a skill directory, or treat `root` itself as the single
    file for an agent) and return {"main": bucket, "tests": bucket}.
    `tracked` is the set from `_tracked_files` (None = count every file).
    """
    entry = {"main": _empty_bucket(), "tests": _empty_bucket()}
    if single_file:
        files: Iterable[Path] = [root] if _is_tracked(root, tracked) else []
        base = root.parent
    else:
        files = sorted(
            p for p in root.rglob("*") if p.is_file() and _is_tracked(p, tracked)
        )
        base = root
    for path in files:
        if path.suffix not in COVERED_EXTENSIONS:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        counts = count_literals(text)
        rel = path.relative_to(base) if not single_file else Path(path.name)
        if (
            root.name == "orchestrate"
            and rel.parts[:1] == ("references",)
            and rel.parts[:2] != ("references", "seat-cards")
        ):
            counts["personal_home"] = len(_PERSONAL_HOME_RE.findall(text))
            counts["total"] += counts["personal_home"]
        column = classify(rel)
        _add(entry[column], counts)
    return entry


def _has_tracked_file(directory: Path, tracked) -> bool:
    if tracked is None:
        return True
    prefix = directory.resolve()
    return any(prefix in f.parents for f in tracked)


def scan_tree(
    skills_root: Path,
    agents_root: Path,
    integrations_root=None,
    ignored_only=None,
    jobs_root=None,
    lanes_root=None,
) -> dict:
    """SEAM C. Walk skills_root/*/ and integrations_root/*/ (one row per
    immediate subdirectory of either; both land in the "skills" section, and a
    name present in both trees is an error), scripts/adapters/ (merged into the
    ai-coding-tasks row), and agents_root/*.md (one row per file), returning the nested counts dict
    that IS the baseline/current schema shared by --baseline/--check/--table.

    Inside a git work tree only tracked files count, and a skill directory
    with no tracked file is skipped; each skipped directory is appended to
    `ignored_only` (a list, when given) so the caller can name it.
    """
    skills_tracked = _tracked_files(skills_root) if skills_root.is_dir() else None
    integrations_tracked = (
        _tracked_files(integrations_root)
        if integrations_root is not None and integrations_root.is_dir()
        else None
    )
    jobs_tracked = (
        _tracked_files(jobs_root)
        if jobs_root is not None and jobs_root.is_dir()
        else None
    )
    lanes_tracked = (
        _tracked_files(lanes_root)
        if lanes_root is not None and lanes_root.is_dir()
        else None
    )
    agents_tracked = _tracked_files(agents_root) if agents_root.is_dir() else None

    def _live_dirs(root, tracked, needs_skill_md=False):
        if root is None or not root.is_dir():
            return []
        kept = []
        for p in sorted(q for q in root.iterdir() if q.is_dir()):
            # install.sh discovers jobs/ skills as jobs/*/SKILL.md, so a jobs/
            # folder with no SKILL.md (a shared helper folder such as
            # jobs/_lib) is not a skill and is not a duplicate of skills/_lib.
            if needs_skill_md and not (p / "SKILL.md").is_file():
                continue
            if _has_tracked_file(p, tracked):
                kept.append(p)
            elif ignored_only is not None:
                ignored_only.append(p)
        return kept

    skill_dirs = _live_dirs(skills_root, skills_tracked)
    integration_dirs = _live_dirs(integrations_root, integrations_tracked)
    job_dirs = _live_dirs(jobs_root, jobs_tracked, needs_skill_md=True)
    skill_paths = {child.name: child for child in skill_dirs}
    integration_paths = {child.name: child for child in integration_dirs}
    job_paths = {child.name: child for child in job_dirs}
    duplicates = {}
    for name in skill_paths.keys() & integration_paths.keys():
        duplicates[name] = (skill_paths[name], integration_paths[name])
    for name in skill_paths.keys() & job_paths.keys():
        duplicates[name] = (skill_paths[name], job_paths[name])
    for name in integration_paths.keys() & job_paths.keys():
        duplicates[name] = (integration_paths[name], job_paths[name])
    if duplicates:
        raise DuplicateSkillNameError(duplicates)

    skills = {
        child.name: _scan_one_root(child, single_file=False, tracked=tracked)
        for children, tracked in (
            (skill_dirs, skills_tracked),
            (integration_dirs, integrations_tracked),
            (job_dirs, jobs_tracked),
        )
        for child in children
    }
    skills = dict(sorted(skills.items()))
    # The ai-coding-tasks row is synthesized from lanes only when lanes has a
    # tracked file; otherwise an empty or poisoned index would still leave a
    # zero-count row behind and defeat the zero-skills refusal in main().
    if (
        lanes_root is not None
        and lanes_root.is_dir()
        and _has_tracked_file(lanes_root, lanes_tracked)
    ):
        lanes_entry = _scan_one_root(lanes_root, single_file=False, tracked=lanes_tracked)
        ai_entry = skills.setdefault(
            "ai-coding-tasks", {"main": _empty_bucket(), "tests": _empty_bucket()}
        )
        _add(ai_entry["main"], lanes_entry["main"])
        _add(ai_entry["tests"], lanes_entry["tests"])

    agents: dict = {}
    if agents_root.is_dir():
        for child in sorted(agents_root.glob("*.md")):
            agents[child.stem] = _scan_one_root(
                child, single_file=True, tracked=agents_tracked
            )

    total = sum(e["main"]["total"] for e in skills.values()) + sum(
        e["main"]["total"] for e in agents.values()
    )
    tests_total = sum(e["tests"]["total"] for e in skills.values()) + sum(
        e["tests"]["total"] for e in agents.values()
    )
    return {"skills": skills, "agents": agents, "total": total, "tests_total": tests_total}


# --- SEAM D ------------------------------------------------------------


def _iter_entries(tree: dict):
    for kind in ("skills", "agents"):
        for name, entry in tree.get(kind, {}).items():
            yield kind, name, entry


def compare(baseline: dict, current: dict) -> tuple[list, int]:
    """SEAM D. Pure function over two nested counts dicts (baseline,
    current — same shape scan_tree produces). Returns (violations, exit
    code). A violation is any skill/agent whose MAIN total in `current`
    exceeds its MAIN total in `baseline` (a missing baseline entry is 0).
    The tests column never gates — see the module docstring.
    """
    baseline_main = {}
    for kind, name, entry in _iter_entries(baseline):
        baseline_main[(kind, name)] = entry["main"]

    violations = []
    for kind, name, entry in _iter_entries(current):
        current_total = entry["main"]["total"]
        previous = baseline_main.get((kind, name), {})
        baseline_total = previous.get("total", 0)
        if current_total > baseline_total:
            violations.append(
                {
                    "kind": kind,
                    "name": name,
                    "baseline": baseline_total,
                    "current": current_total,
                }
            )
        if entry["main"].get("personal_home", 0) > previous.get("personal_home", 0):
            violations.append(
                {
                    "kind": kind,
                    "name": name,
                    "baseline": previous.get("personal_home", 0),
                    "current": entry["main"]["personal_home"],
                    "category": "personal_home",
                }
            )
    violations.sort(key=lambda v: (v["kind"], v["name"]))
    return violations, (1 if violations else 0)


# --- SEAM E: CLI ------------------------------------------------------------


def _format_table(current: dict) -> str:
    lines = []
    for kind in ("skills", "agents"):
        entries = current.get(kind, {})
        if not entries:
            continue
        lines.append(f"{kind}:")
        for name in sorted(entries):
            entry = entries[name]
            m, t = entry["main"], entry["tests"]
            lines.append(
                f"  {name}: main={m['total']} "
                f"(foundry={m['foundry']} herald={m['herald']} "
                f"memory_index={m['memory_index']} personal_home={m['personal_home']}) "
                f"tests={t['total']}"
            )
    return "\n".join(lines)


def _format_violations(violations: list) -> str:
    lines = ["per-skill/agent diff (rows that rose):"]
    for v in violations:
        category = f" {v['category']}" if "category" in v else ""
        lines.append(f"  {v['kind']}/{v['name']}{category}: {v['baseline']} -> {v['current']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", action="store_true", help="write scripts/coupling-baseline.json from the current tree")
    parser.add_argument("--check", action="store_true", help="exit 1 if any skill/agent's main count rose over the baseline")
    parser.add_argument("--table", action="store_true", help="print the standing line + full per-skill/agent table (never gates)")
    parser.add_argument("--skills-root", default=str(DEFAULT_SKILLS_ROOT))
    parser.add_argument("--integrations-root", default=None, help="default: integrations/ beside --skills-root")
    parser.add_argument("--jobs-root", default=None, help="default: jobs/ beside --skills-root")
    parser.add_argument("--lanes-root", default=None, help="default: scripts/adapters beside --skills-root")
    parser.add_argument("--agents-root", default=str(DEFAULT_AGENTS_ROOT))
    parser.add_argument("--baseline-path", default=str(DEFAULT_BASELINE_PATH))
    args = parser.parse_args(argv)

    if not (args.baseline or args.check or args.table):
        parser.print_usage(sys.stderr)
        print("coupling_gauge: one of --baseline, --check, --table is required", file=sys.stderr)
        return 2

    skills_root = Path(args.skills_root)
    agents_root = Path(args.agents_root)
    baseline_path = Path(args.baseline_path)

    integrations_root = Path(args.integrations_root) if args.integrations_root else skills_root.parent / "integrations"
    jobs_root = Path(args.jobs_root) if args.jobs_root else skills_root.parent / "jobs"
    lanes_root = Path(args.lanes_root) if args.lanes_root else skills_root.parent / "scripts" / "adapters"
    ignored_only: list = []
    try:
        current = scan_tree(
            skills_root,
            agents_root,
            integrations_root,
            ignored_only,
            jobs_root=jobs_root,
            lanes_root=lanes_root,
        )
    except (DuplicateSkillNameError, TrackedPathMismatchError, GitListFilesError) as exc:
        print(exc, file=sys.stderr)
        return 2
    for skipped in ignored_only:
        print(f"coupling_gauge: ignored-only skill dir skipped (no tracked files): {skipped}")

    if not current["skills"]:
        print("coupling_gauge: zero tracked skills found", file=sys.stderr)
        return 2

    if args.baseline:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"coupling_gauge: wrote baseline to {baseline_path} (total={current['total']})")
        return 0

    # --check and/or --table both need an existing baseline to diff against.
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"coupling_gauge: could not read baseline at {baseline_path}: {exc}", file=sys.stderr)
        return 2

    baseline_total = baseline.get("total", 0)
    print(f"literals: {baseline_total} → {current['total']}")

    if args.table:
        print(_format_table(current))

    exit_code = 0
    if args.check:
        violations, exit_code = compare(baseline, current)
        if violations:
            print(_format_violations(violations))
            if any(v.get("category") == "personal_home" for v in violations):
                references = skills_root / "orchestrate" / "references"
                for path in sorted(references.rglob("*")):
                    if path.is_file() and "seat-cards" not in path.relative_to(references).parts:
                        if _PERSONAL_HOME_RE.search(path.read_text(encoding="utf-8", errors="replace")):
                            print(f"  personal_home file: {path}")
        else:
            print("coupling_gauge --check: OK (no skill/agent's main count rose)")

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
