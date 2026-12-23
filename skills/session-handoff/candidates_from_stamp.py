#!/usr/bin/env python3
"""Build `inseat_build_rail.py --candidates` JSON from a stamp's candidate table.

CF6 / INPUT (hh) (session #295 finding (5)): the close assembles the
candidates JSON from the stamp's own table via `gh pr view --json
commits,headRefName`, rather than omitting `--candidates` and PASSing on
nothing. This module is that builder.

CLI:
  python3 candidates_from_stamp.py <stamp-file> [--repo <owner/repo>...]
      [--gh-json <fixture-json>] [--output <file>]

`--gh-json` is the test seam: a fixture of already-fetched `gh pr view`
payloads, so CI never hits the network. Without it, each parsed PR is
fetched live.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from inseat_build_rail import extract_stamp_body

# `smithadifd/claude-toolkit#123`, `foundry#126`, or a bare `#295`.
_PR_REF_RE = re.compile(
    r"(?:(?P<label>[A-Za-z0-9][A-Za-z0-9_-]*"
    r"(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?"
    r"|[A-Za-z0-9][A-Za-z0-9_.-]*)#|#)(?P<num>\d+)\b"
)
_TABLE_SEP_CELL_RE = re.compile(r"^:?-+:?$")
_COMMIT_PASSTHROUGH = (
    "committedDate",
    "messageHeadline",
    "parents",
    "authoredDate",
    "messageBody",
)

GhView = Callable[[int, str], dict]


@dataclass(frozen=True)
class StampPrRef:
    """One PR cell from the stamp's candidate table."""

    label: str | None  # text before `#` (`owner/repo` or `repo`), if any
    number: int
    raw: str  # `owner/repo#123`, `foundry#126`, or `#295`


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if not stripped.startswith("|"):
        return []
    body = stripped[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [cell.strip() for cell in body.split("|")]


def _header_name(cell: str) -> str:
    return cell.strip().strip("*").strip().lower()


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(
        _TABLE_SEP_CELL_RE.fullmatch(cell.replace(" ", "")) for cell in cells
    )


def parse_candidate_pr_refs(stamp_text: str) -> list[StampPrRef]:
    """Read `owner/repo#n`, `repo#n`, or `#n` candidate-table PR cells.

    Only the last `## Session #N` body is scanned (this close's stamp), so a
    full SoT does not leak prior sessions' tables. Tables without a `PR`
    column (queue tables) are ignored.
    """
    body = extract_stamp_body(stamp_text)
    refs: list[StampPrRef] = []
    pr_col: int | None = None
    seen: set[tuple[str | None, int]] = set()

    for line in body.splitlines():
        cells = _split_md_row(line)
        if not cells:
            pr_col = None
            continue
        if _is_separator_row(cells):
            continue
        if pr_col is None:
            for i, cell in enumerate(cells):
                if _header_name(cell) == "pr":
                    pr_col = i
                    break
            continue
        if pr_col >= len(cells):
            continue
        cell = cells[pr_col].strip().strip("`").strip()
        if not cell or cell in {"—", "-", "n/a", "none"}:
            continue
        m = _PR_REF_RE.match(cell.lstrip("`*_ ["))
        if not m:
            continue
        label = m.group("label")
        number = int(m.group("num"))
        key = (label, number)
        if key in seen:
            continue
        seen.add(key)
        raw = f"{label}#{number}" if label else f"#{number}"
        refs.append(StampPrRef(label=label, number=number, raw=raw))
    return refs


def _index_gh_json(payload: object) -> dict[str, dict]:
    """Map PR-ref keys onto `gh pr view --json commits,headRefName` payloads."""
    index: dict[str, dict] = {}

    def _add(key: str, value: dict) -> None:
        token = key.strip().strip("`")
        if not token:
            return
        index[token] = value
        m = _PR_REF_RE.search(token)
        if m:
            num = m.group("num")
            label = m.group("label")
            index[f"#{num}"] = value
            index[num] = value
            if label:
                index[f"{label}#{num}"] = value

    if isinstance(payload, dict):
        looks_like_view = "commits" in payload or "headRefName" in payload
        looks_like_map = any("#" in str(k) or str(k).isdigit() for k in payload)
        if looks_like_view and not looks_like_map:
            raise ValueError(
                "gh-json object is a single PR view; pass a map keyed by "
                "owner#n / #n, or a list of {pr, headRefName, commits}"
            )
        for key, value in payload.items():
            if isinstance(value, dict):
                _add(str(key), value)
        return index

    if isinstance(payload, list):
        for item in payload:
            if not isinstance(item, dict):
                continue
            keys: list[str] = []
            for field in ("pr", "pr_ref", "ref"):
                raw = item.get(field)
                if raw:
                    keys.append(str(raw))
            repo = item.get("repo") or item.get("repository")
            number = item.get("number")
            if number is not None:
                keys.append(f"#{number}")
                keys.append(str(number))
                if repo:
                    repo_s = str(repo).strip()
                    keys.append(f"{repo_s}#{number}")
                    name = repo_s.rsplit("/", 1)[-1]
                    keys.append(f"{name}#{number}")
            if not keys:
                continue
            for key in keys:
                _add(key, item)
        return index

    raise ValueError(
        "gh-json must be an object keyed by owner#n / #n, or a list of "
        "{pr, headRefName, commits} objects"
    )


def _lookup_payload(index: dict[str, dict], ref: StampPrRef) -> dict | None:
    if ref.label and "/" in ref.label:
        return index.get(ref.raw)
    candidates = []
    if ref.label:
        candidates.append(ref.raw)
        candidates.append(f"{ref.label}#{ref.number}")
    candidates.append(f"#{ref.number}")
    candidates.append(str(ref.number))
    for key in candidates:
        payload = index.get(key)
        if payload is not None:
            return payload
    return None


def resolve_repo(ref: StampPrRef, repos: list[str]) -> str | None:
    """Pick the `--repo owner/name` that matches a stamp PR cell."""
    if ref.label and "/" in ref.label:
        return ref.label
    if not repos:
        return None
    if ref.label:
        wanted = ref.label.lower()
        for repo in repos:
            owner, _, name = repo.partition("/")
            if name.lower() == wanted or owner.lower() == wanted:
                return repo
            if repo.lower() == wanted:
                return repo
        return None
    if len(repos) == 1:
        return repos[0]
    return None


def _gh_pr_view(number: int, repo: str) -> dict:
    proc = subprocess.run(
        [
            "gh",
            "pr",
            "view",
            str(number),
            "-R",
            repo,
            "--json",
            "commits,headRefName",
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"gh pr view {number} -R {repo} failed: {err}")
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"gh pr view {number} -R {repo} returned invalid JSON: {e}"
        ) from e
    if not isinstance(payload, dict):
        raise RuntimeError(
            f"gh pr view {number} -R {repo} returned a non-object payload"
        )
    return payload


_MERGE_HEADLINE_RE = re.compile(
    r"^Merge (?:(?:remote-tracking )?branch '[^']+'|pull request #\d+|tag '[^']+')(?:$|\s)",
    re.IGNORECASE,
)

def _normalize_commit(commit: dict) -> dict:
    item: dict = {
        "oid": (commit.get("oid") or commit.get("sha") or "").strip(),
    }
    for key in _COMMIT_PASSTHROUGH:
        if key in commit:
            item[key] = commit[key]
    if "parents" not in item:
        headline = (commit.get("messageHeadline") or commit.get("message") or "").strip()
        if _MERGE_HEADLINE_RE.match(headline):
            item["parents"] = 2
    return item


def candidate_object(payload: dict) -> dict:
    """Shape one `gh pr view` payload for `inseat_build_rail.py --candidates`."""
    head = (
        payload.get("headRefName") or payload.get("branch") or ""
    )
    if isinstance(head, str):
        head = head.strip()
    else:
        head = str(head).strip()
    commits_in = payload.get("commits") or []
    commits: list[dict] = []
    if isinstance(commits_in, list):
        for commit in commits_in:
            if isinstance(commit, dict):
                commits.append(_normalize_commit(commit))
    return {"headRefName": head, "commits": commits}


def build_candidates(
    stamp_text: str,
    repos: list[str] | None = None,
    gh_json: object | None = None,
    gh_view: GhView | None = None,
) -> list[dict]:
    """Parse the stamp table and assemble the rail's candidates list."""
    refs = parse_candidate_pr_refs(stamp_text)
    if not refs:
        raise ValueError("no candidate references found in stamp table")
    repo_list = [r.strip() for r in (repos or []) if r and r.strip()]
    index = _index_gh_json(gh_json) if gh_json is not None else None
    viewer = gh_view or _gh_pr_view
    out: list[dict] = []
    for ref in refs:
        payload: dict | None = None
        if index is not None:
            payload = _lookup_payload(index, ref)
            if payload is None:
                raise ValueError(
                    f"no gh-json entry for {ref.raw} — fixture must cover "
                    f"every candidate-table PR"
                )
        else:
            repo = resolve_repo(ref, repo_list)
            if repo is None:
                hint = (
                    "pass --repo <owner/repo> matching the PR cell"
                    if ref.label
                    else "pass --repo <owner/repo> (bare #n needs a repo)"
                )
                raise ValueError(f"could not resolve repo for {ref.raw} — {hint}")
            payload = viewer(ref.number, repo)
        obj = candidate_object(payload)
        if not obj["headRefName"]:
            raise ValueError(f"{ref.raw} has no headRefName")
        out.append(obj)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="candidates_from_stamp.py",
        description=(
            "Read a session stamp's candidate-table PR column and emit the "
            "JSON array inseat_build_rail.py --candidates consumes."
        ),
    )
    parser.add_argument(
        "stamp_file",
        help="Stamp text (or a SoT containing this close's stamp); - for stdin",
    )
    parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="OWNER/REPO",
        help=(
            "GitHub repo for gh pr view / for resolving a stamp cell "
            "(repeatable; foundry#126 matches smithadifd/foundry)"
        ),
    )
    parser.add_argument(
        "--gh-json",
        type=Path,
        default=None,
        help=(
            "Fixture of already-fetched gh pr view payloads (object keyed "
            "by owner/repo#n / repo#n / #n, or a list of "
            "{pr, headRefName, commits}); "
            "no network when set"
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Write JSON here instead of stdout",
    )
    args = parser.parse_args(argv)

    if args.stamp_file != "-":
        try:
            stamp_text = Path(args.stamp_file).read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError as e:
            print(f"ERROR: could not read stamp file {args.stamp_file}: {e}", file=sys.stderr)
            return 2
    else:
        stamp_text = sys.stdin.read()

    gh_payload: object | None = None
    if args.gh_json is not None:
        try:
            gh_payload = json.loads(args.gh_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            print(f"ERROR: could not read --gh-json {args.gh_json}: {e}", file=sys.stderr)
            return 2

    try:
        candidates = build_candidates(
            stamp_text, repos=args.repo, gh_json=gh_payload
        )
    except (ValueError, RuntimeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    text = json.dumps(candidates, indent=2) + "\n"
    if args.output is not None:
        try:
            args.output.write_text(text, encoding="utf-8")
        except OSError as e:
            print(f"ERROR: could not write {args.output}: {e}", file=sys.stderr)
            return 2
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
