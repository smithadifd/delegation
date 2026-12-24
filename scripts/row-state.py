#!/usr/bin/env python3
"""One status line per lane root, so a seat does not probe row state by hand.

Usage:
    row-state.py --scratch DIR [--row ID]

Reads <DIR>/lane-roots.tsv (format: scripts/lane_roots.py) and prints one line
per registered worktree root:

    <ID> <branch> head=<short> commits=<n> dirty=<n> PR=<owner/repo#N|-> \
draft=<y|n|-> ci=<tally|pending|-> lane=<rc|-> handback=<present|absent>

  ID        the worktree directory's base name, or for roll-queue.sh's
            <DIR>/<ID>/worktree shape (canonical path, under this DIR)
            its parent's base name (the registry stores no row id)
  commits   commits ahead of origin/main (? when that ref is unreadable)
  dirty     lines of `git status --porcelain`
  PR        found with one `gh pr view <branch>` per root, owner/repo from the
            clone's `origin` remote; - when there is no PR or gh fails
  ci        `ok:<n>` plus `skip:<names>` and `fail:<names>` when any job
            skipped or failed; `pending` while any job is unfinished; `-`
            without a PR or checks; `!stale` is appended when the PR head is
            not the worktree HEAD
  lane      exit_status of the newest lane-result/v1 json under
            <DIR>/handback/<ID>-r*/, named <DIR>/<ID>-*.json, or roll-queue.sh's
            <DIR>/<ID>/run-r*.json
  handback  a handback*.md exists under <DIR>/handback/<ID>-r*/

Read-only. Lines are cut to 240 characters. With --row, only that ID prints
(case-insensitive). Exit 0; 2 on a bad argument or an unreadable registry.
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_roots  # noqa: E402

MAX_LINE = 240


def run(cmd):
    done = subprocess.run(cmd, capture_output=True, text=True)
    return done.returncode, done.stdout.strip()


def git(path, *args):
    return run(["git", "-C", path, *args])


def slug_of(repo):
    rc, url = git(repo, "remote", "get-url", "origin")
    if rc != 0:
        return None
    match = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$", url)
    return match.group(1) if match else None


def ci_tally(rollup):
    ok, skipped, failed, pending = 0, [], [], 0
    for item in rollup or []:
        name = item.get("name") or item.get("context") or "?"
        if item.get("__typename") == "StatusContext" or "state" in item:
            state = (item.get("state") or "").upper()
            if state == "SUCCESS":
                ok += 1
            elif state in ("PENDING", "EXPECTED", ""):
                pending += 1
            else:
                failed.append(name)
            continue
        if (item.get("status") or "").upper() != "COMPLETED":
            pending += 1
            continue
        conclusion = (item.get("conclusion") or "").upper()
        if conclusion in ("SUCCESS", "NEUTRAL"):
            ok += 1
        elif conclusion == "SKIPPED":
            skipped.append(name)
        else:
            failed.append(name)
    if not rollup:
        return "-"
    parts = ["ok:%d" % ok]
    if pending:
        parts.append("pending:%d" % pending)
    if skipped:
        parts.append("skip:" + ",".join(skipped))
    if failed:
        parts.append("fail:" + ",".join(failed))
    return " ".join(parts)


def lane_rc(scratch, row):
    paths = glob.glob(os.path.join(scratch, "handback", row + "-r*", "*.json"))
    paths += glob.glob(os.path.join(scratch, row + "-*.json"))
    # roll-queue.sh writes a nested-worktree lane's envelope at <scratch>/<row>/run-r<N>.json.
    paths += glob.glob(os.path.join(scratch, row, "run-r*.json"))
    for path in sorted(paths, key=os.path.getmtime, reverse=True):
        try:
            with open(path, encoding="utf-8") as stream:
                envelope = json.load(stream)
        except (OSError, ValueError):
            continue
        if isinstance(envelope, dict) and envelope.get("schema") == "lane-result/v1":
            return str(envelope.get("exit_status", "-"))
    return "-"


def row_id(scratch, path):
    """A lane root's row ID: its base name, or <ID> for <scratch>/<ID>/worktree.

    roll-queue.sh runs a nested-worktree lane in <scratch>/<ID>/worktree, so every
    nested-worktree root's base name is `worktree`; the row is the folder above it. Only a root
    whose canonical path is exactly that shape under this scratch gets the
    parent's name; any other root, one named `worktree` elsewhere included,
    keeps its own base name.
    """
    canonical = os.path.realpath(path)
    parent = os.path.dirname(canonical)
    if (os.path.basename(canonical) == "worktree"
            and os.path.dirname(parent) == os.path.realpath(scratch)):
        return os.path.basename(parent)
    return os.path.basename(path.rstrip("/"))


def line_for(scratch, path, repo, branch):
    row = row_id(scratch, path)
    _, head = git(path, "rev-parse", "--short", "HEAD")
    _, full = git(path, "rev-parse", "HEAD")
    rc, ahead = git(path, "rev-list", "--count", "origin/main..HEAD")
    _, status = git(path, "status", "--porcelain")
    dirty = len(status.splitlines()) if status else 0
    pr, draft, ci, stale = "-", "-", "-", ""
    slug = slug_of(repo)
    if slug and branch != "(detached)":
        grc, out = run(["gh", "pr", "view", branch, "--repo", slug, "--json",
                        "number,isDraft,headRefOid,statusCheckRollup"])
        if grc == 0 and out:
            try:
                data = json.loads(out)
                pr = "%s#%s" % (slug, data.get("number"))
                draft = "y" if data.get("isDraft") else "n"
                ci = ci_tally(data.get("statusCheckRollup"))
                if data.get("headRefOid") != full:
                    stale = " !stale"
            except ValueError:
                pass
    hb = glob.glob(os.path.join(scratch, "handback", row + "-r*", "handback*.md"))

    def build(branch_text, ci_text):
        return "%s %s head=%s commits=%s dirty=%d PR=%s draft=%s ci=%s%s lane=%s handback=%s" % (
            row, branch_text, head or "?", ahead if rc == 0 else "?", dirty, pr, draft,
            ci_text, stale, lane_rc(scratch, row), "present" if hb else "absent")

    # Only the variable-width names are shortened (CI names, then the branch);
    # every state field, lane= and handback= included, always survives.
    text = build(branch, ci)
    over = len(text) - MAX_LINE
    if over > 0:
        keep = max(len(ci) - over - 3, 0)
        text = build(branch, ci[:keep] + "...")
        over = len(text) - MAX_LINE
    if over > 0:
        keep = max(len(branch) - over - 3, 0)
        text = build(branch[:keep] + "...", "...")
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--scratch", required=True)
    parser.add_argument("--row")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 2
    try:
        rows = lane_roots.rows(args.scratch)
    except OSError as exc:
        print("row-state: %s" % exc, file=sys.stderr)
        return 2
    for row in rows:
        fields = row.split("\t")
        if len(fields) < 3:
            continue
        path, repo, branch = fields[0], fields[1], fields[2]
        if args.row and row_id(args.scratch, path).lower() != args.row.lower():
            continue
        print(line_for(args.scratch, path, repo, branch))
    return 0


if __name__ == "__main__":
    sys.exit(main())
