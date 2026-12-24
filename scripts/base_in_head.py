#!/usr/bin/env python3
"""Check that a base branch's current tip is already in a pull request's head.

  base_in_head.py <owner> <name> <full 40-hex head sha> <base branch name>

scripts/merge-pr.sh runs this as its last read before the merge call. It makes
one read-only call, `gh api repos/<owner>/<name>/compare/<base>...<sha>`, and
passes only when GitHub reports the head is not behind the base branch's tip
(`behind_by` 0, status `ahead` or `identical`). When the tip is an ancestor of
the head, any CI run on that head, a rerun included, tested exactly the tree
that merges. A run on a pull request tests a merge of the head into the base
as it stood when the run was created, and a rerun keeps that merge, so once
the base branch has moved a green run says nothing about the code that would
merge.

On success it prints `ok`. Otherwise it prints one refusal line and exits 2:
  base_not_in_head            the head is behind the base branch's tip
  base_compare_failed         the gh call failed or could not start
  base_compare_unparseable    the response is not the shape described above
  base_in_head_argument_invalid
It never passes on a read it cannot interpret.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.parse

USAGE = "usage: base_in_head.py <owner> <name> <full sha> <base branch name>"
SLUG_PART = re.compile(r"[A-Za-z0-9_.-]+")
SHA = re.compile(r"[0-9a-f]{40}")
# What git allows in a branch name, less what would change the endpoint's path.
BRANCH = re.compile(r"[^\x00-\x20\x7f~^:?*\[\\]+")
STATUSES_NOT_BEHIND = ("ahead", "identical")
STATUSES_BEHIND = ("behind", "diverged")


class Refusal(Exception):
    pass


def endpoint(owner: str, name: str, sha: str, base: str) -> str:
    if not SLUG_PART.fullmatch(owner) or not SLUG_PART.fullmatch(name):
        raise Refusal("base_in_head_argument_invalid: <owner>/<name>")
    if not SHA.fullmatch(sha):
        raise Refusal("base_in_head_argument_invalid: <full sha>")
    if not BRANCH.fullmatch(base) or ".." in base or base.startswith("/") or base.endswith("/"):
        raise Refusal("base_in_head_argument_invalid: <base branch name>")
    return "repos/%s/%s/compare/%s...%s" % (owner, name, urllib.parse.quote(base, safe="/"), sha)


def count(doc: dict, key: str) -> int:
    value = doc.get(key)
    # bool is an int in Python; a true/false here is not a count.
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Refusal("base_compare_unparseable: %s is %s, not a count" % (key, json.dumps(value)))
    return value


def decide(raw: bytes, base: str, sha: str) -> str:
    try:
        doc = json.loads(raw)
    except ValueError:
        raise Refusal("base_compare_unparseable: the response is not JSON")
    if not isinstance(doc, dict):
        raise Refusal("base_compare_unparseable: the response is not an object")
    behind = count(doc, "behind_by")
    count(doc, "ahead_by")
    status = doc.get("status")
    if status not in STATUSES_NOT_BEHIND + STATUSES_BEHIND:
        raise Refusal("base_compare_unparseable: status is %s" % json.dumps(status))
    if (behind == 0) != (status in STATUSES_NOT_BEHIND):
        raise Refusal("base_compare_unparseable: status %s with behind_by %d" % (status, behind))
    tip = doc.get("base_commit")
    tip = tip.get("sha") if isinstance(tip, dict) else None
    if not isinstance(tip, str) or not SHA.fullmatch(tip):
        raise Refusal("base_compare_unparseable: base_commit.sha is missing")
    if behind:
        raise Refusal(
            "base_not_in_head: the head %s is %d commit(s) behind %s at %s (status %s); "
            "update the branch, wait for CI, then run scripts/merge-pr.sh; "
            "re-review only if a PR file changed or merge-pr.sh's fallback refused"
            % (sha, behind, base, tip, status)
        )
    return "ok"


def check(owner: str, name: str, sha: str, base: str) -> str:
    path = endpoint(owner, name, sha, base)
    try:
        done = subprocess.run(["gh", "api", path], capture_output=True)
    except OSError as error:
        raise Refusal("base_compare_failed: gh api %s could not start: %s" % (path, error.strerror))
    if done.returncode != 0:
        said = done.stderr.decode("utf-8", "replace").strip().splitlines()
        tail = (": " + said[-1][:200]) if said else ""
        raise Refusal("base_compare_failed: gh api %s exited %d%s" % (path, done.returncode, tail))
    return decide(done.stdout, base, sha)


def main(argv: list) -> int:
    if len(argv) != 4:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        print(check(*argv))
    except Refusal as refusal:
        print(refusal)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
