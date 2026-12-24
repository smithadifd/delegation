#!/usr/bin/env python3
"""Prepare a head-bound proposal from a builder return, or check it before READY.

Usage: roll-prepare-decisions.py ID RETURN HEAD --pr owner/repo#N [--candidate-only]
The existing derive-only CLI is the sole value parser. Coverage uses its
str.splitlines() units: every line containing a bare D-number token must
survive as a derived record, including underscore-emphasized tokens. This
fails closed: even otherwise valid returns mentioning D-numbers in prose
can be refused. None is accepted only with no D line. Item notes and receipt
stores are not read.

The reviewer-facing copy is RETURN.decisions-HEAD.txt (one UTF-8 line including
its final LF), capped at 8192 bytes. Larger values remain legal in the ledger
(up to 100000 bytes); --check does not impose the reviewer-copy cap. A build
whose copy exceeds the cap must return a shorter index, never a truncated one.
Use --candidate-only, hand reviewers its file, then rerun without that flag
to propose before final approval. The sha256 proves emitted bytes only.

A proposal is write-once in row-item. After emission, a live PR-head read must
still equal HEAD before proposing. No API can atomically lock a remote push and
a local ledger write: a later push needs a new preparation and review, and the
merge guard's head pin remains authoritative. A changed return also needs new
review. Concurrent ledger writers retain row-item's terminal conflict rule;
concurrent candidate writers serialize on the return file, replacing the copy
atomically. An interrupted emission is safe to retry; an interrupted proposal
write is retried identically. Neither retry overwrites a conflicting proposal.
"""
from __future__ import annotations

import argparse
from collections import Counter
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from row_item import decisions_agree, decisions_form

ROOT = Path(__file__).resolve().parents[1]
ROW_ITEM = ROOT / "scripts" / "row-item.sh"
DERIVER = ROOT / "skills" / "session-handoff" / "row_state_writeback.py"
REVIEW_COPY_MAX = 8192
# Case-insensitive on purpose: a lowercase label ("d2:") is never derived (the
# deriver is case-sensitive), so it must still be counted here to refuse.
D_TOKEN = re.compile(r"\bD[0-9]+\b", re.IGNORECASE)
D_VALUE = re.compile(r"(?:^| · )(D[0-9]+): ")


class Refusal(ValueError):
    def __init__(self, reason, code=3):
        super().__init__(reason)
        self.code = code


def run(argv):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", timeout=600, check=False)


def open_return(path):
    """Open without following symlinks or blocking on FIFOs; validate before reading."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_NOFOLLOW", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("return is not a regular file")
        return os.fdopen(fd, "r", encoding="utf-8")
    except (OSError, ValueError):
        os.close(fd)
        raise


def read_return(path):
    with open_return(path) as source:
        return source.read()


def derive(item, path, pr):
    try:
        source = read_return(path)
    except (OSError, UnicodeError) as exc:
        raise Refusal(f"DECISIONS owed: {item} return={path} ({type(exc).__name__})") from None
    result = run([sys.executable, str(DERIVER), "--derive-only", "--row", item,
                  "--pr", pr, "--decision-return", str(path)])
    value = result.stdout.removesuffix("\n")
    # Match the deriver's line units, not regex MULTILINE's LF-only anchors.
    # Underscores can delimit Markdown emphasis; do not hide a token in _Dn_.
    lines = Counter(match[0] for line in source.splitlines()
                    if (match := D_TOKEN.search(line.replace("_", " "))))
    # A record's text must not masquerade as another derived record.
    if (result.returncode != 0 or decisions_form(value) not in ("records", "attested")
            or re.search(r" · D[0-9]+: ", source)
            or lines - Counter(D_VALUE.findall(value))):
        raise Refusal(f"DECISIONS owed: {item} return={path} (malformed or incomplete decisions)")
    # Detect a builder replacing its return while the parser was reading it.
    if read_return(path) != source:
        raise Refusal(f"DECISIONS owed: {item} return={path} (return changed during derivation)")
    return value, source


def row(item, verb, head, args, value=None):
    argv = ["bash", str(ROW_ITEM), verb, item, "--head", head,
            "--harness", args.harness, "--agent", args.agent]
    if args.db:
        argv += ["--db", args.db]
    if value is not None:
        argv += ["--value=" + value]
    return run(argv)


def show(item, head, args):
    result = row(item, "decisions-show", head, args)
    if result.returncode == 1 and result.stderr.startswith("row_item_decisions_unreviewed"):
        return None
    if result.returncode != 0 or not result.stdout.startswith("DECISIONS: "):
        raise Refusal(f"roll_prepare_decisions_proposal_unreadable: {item} head={head}")
    value = result.stdout[11:].removesuffix("\n")
    if decisions_form(value) not in ("records", "attested"):
        raise Refusal(f"roll_prepare_decisions_proposal_unreadable: {item} head={head}")
    return value


def check(item, path, head, pr, args):
    value, _ = derive(item, path, pr)
    stored = show(item, head, args)
    if stored is None or not decisions_agree(stored, value):
        raise Refusal(f"roll_prepare_decisions_proposal_drift: {item} head={head} return={path}")
    if args.carried and show(item, args.carried, args) != stored:
        raise Refusal(f"roll_prepare_decisions_carry_mismatch: {item} head={head} carried={args.carried}")
    print(f"ok decisions head={head}")


def prepare(item, path, head, pr, args):
    # flock coordinates helper invocations; the builder must not revise a return
    # already handed to reviewers. Re-read before the irreversible ledger write.
    with open_return(path) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        value, source = derive(item, path, pr)
        data = (value + "\n").encode("utf-8")
        if len(data) > REVIEW_COPY_MAX:
            raise Refusal(f"roll_prepare_decisions_review_copy_over_cap: return={path} bytes={len(data)} max={REVIEW_COPY_MAX}")
        stored = None if args.candidate_only else show(item, head, args)
        if stored is not None and not decisions_agree(stored, value):
            raise Refusal(f"row_item_decisions_proposal_terminal: {item} head={head}")
        candidate = path.with_name(path.name + f".decisions-{head}.txt")
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=candidate.name + ".", delete=False) as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(output.name, candidate)
        print(value)
        print(f"candidate={candidate} sha256={hashlib.sha256(data).hexdigest()} head={head}", flush=True)
        if args.candidate_only:
            return
        repo, number = pr.split("#")
        result = run(["gh", "pr", "view", number, "--repo", repo, "--json", "headRefOid"])
        try:
            live_head = json.loads(result.stdout)["headRefOid"] if result.returncode == 0 else None
        except (ValueError, KeyError, TypeError):
            live_head = None
        if live_head != head:
            raise Refusal(f"roll_prepare_decisions_head_mismatch: expected={head} return={path}")
        if read_return(path) != source:
            raise Refusal(f"DECISIONS owed: {item} return={path} (return changed before proposal)")
        # Always call the verb, even on retry: it arbitrates concurrent writers
        # and preserves the first attestation date, using its own agreement rule.
        result = row(item, "decisions-propose", head, args, value)
        if result.returncode != 0:
            raise Refusal(result.stderr.strip() or "roll_prepare_decisions_proposal_unreadable", result.returncode)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("item")
    parser.add_argument("return_file", type=Path)
    parser.add_argument("head")
    parser.add_argument("--pr", required=True)
    parser.add_argument("--db")
    parser.add_argument("--harness", default="roll-prepare-decisions")
    parser.add_argument("--agent", default="roll-prepare-decisions")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read-only preflight; never creates a proposal or candidate")
    mode.add_argument("--candidate-only", action="store_true", help="emit for reviewers without reading or writing proposals")
    parser.add_argument("--carried", default="")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", args.head) or (args.carried and not re.fullmatch(r"[0-9a-f]{40}", args.carried)):
        parser.error("head must be 40 lowercase hex")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,9}", args.pr):
        parser.error("--pr must be owner/repo#N")
    if args.carried and not args.check:
        parser.error("--carried requires --check")
    try:
        if args.check:
            check(args.item, args.return_file, args.head, args.pr, args)
        else:
            # open_return validates the opened descriptor, not a racy path stat.
            prepare(args.item, args.return_file, args.head, args.pr, args)
        return 0
    except Refusal as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        print(f"DECISIONS owed: {args.item} return={args.return_file} ({type(exc).__name__})", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
