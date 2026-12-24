#!/usr/bin/env python3
"""Toolkit merge entry.

Usage: python3 -I scripts/merge_pr_gate.py URL SHA --items ID[,ID...]
       [--remediation=JOB[,JOB...]]
       python3 -I scripts/merge_pr_gate.py check URL SHA --items ID[,ID...]
       [--remediation=JOB[,JOB...]]

Only the vendored gate merges or writes records. Items remain open for the
caller to close. Refused admission returns 2 before any GitHub or ledger read;
only a confirmed gate result returns 0. Unknown gate outcomes return 4.

Before the gate runs, one separate identity read (the old reader's
PR_IDENTITY_QUERY) is judged by the old reader's identity_check: a merge
train's own pull request (head branch train/..., or label train) refuses
train_pr_never_merges, and an identity that cannot be read refuses
pr_identity_unreadable. The merge path's decisions guard runs in
MergePrRecords.write_intent, before the merge intent.

check is read-only: the same admission and identity veto, the gate's check
(stages 0 to 10, no write-ahead and no merge call), then the decisions guard.
It prints `would-merge URL head=SHA` and exits 0, or refuses with exit 2.
"""
from __future__ import annotations

from pathlib import Path
import sys
import io
import os
import re
import shutil

# Isolated Python does not add the script directory to sys.path.
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import merge_pr_context as context
import merge_pr_stage8

RG = context.RG


def safe_write(stream, text):
    try:
        stream.write(text)
    except Exception:
        # Reporting cannot turn an irreversible, confirmed merge into a refusal.
        pass


class ErrRelay:
    def __init__(self, stream):
        self.stream, self.pending, self.acceptance = stream, "", None

    def write(self, text):
        safe_write(self.stream, text)
        self.pending += text
        while "\n" in self.pending:
            line, self.pending = self.pending.split("\n", 1)
            if self.acceptance is None and line.startswith("unrelated_update_accepted: "):
                self.acceptance = line + "\n"
        return len(text)


def run(argv, *, environ, gh, store_check, out, err, plugin_check=None, prover_factory=None,
        decisions_runner=None):
    try:
        rest = list(argv)
        checking = rest[:1] == ["check"]
        if checking:
            rest = rest[1:]
        args = context.parse(["check" if checking else "merge", *rest])
        relay, buffer = ErrRelay(err), io.StringIO()
        records, transport = context.build(
            args, environ=environ, gh=gh, err=relay, plugin_check=plugin_check,
            prover_factory=prover_factory, decisions_runner=decisions_runner)
    except RG.refusal.Refusal as exc:
        safe_write(err, exc.line() + "\n")
        return 2
    except Exception as exc:
        safe_write(err, f"internal_error: {type(exc).__name__}: {exc}\n")
        return 2

    if checking:
        return check(args, rest, records=records, transport=transport, store_check=store_check,
                     out=out, err=err, relay=relay, buffer=buffer)

    # After entering the gate, an escaping exception is possibly merged.
    try:
        code = RG.gate.run(["merge", *rest], records=records, gh=transport, store_check=store_check,
                           out=buffer, err=relay, ci_stage=merge_pr_stage8.stage_ci)
    except Exception as exc:
        safe_write(err, f"merge-pr: finding: gate_exception {type(exc).__name__}: {exc}\n")
        return 4
    if code == 0:
        if relay.acceptance is not None:
            safe_write(out, relay.acceptance)
        safe_write(out, f"merge-pr: merged {args.url} head={args.sha} squash\n")
        line = buffer.getvalue()
        expected = rf"merged {re.escape(args.url)} head={args.sha} merge_commit=[0-9a-f]{{40}}\n"
        if re.fullmatch(expected, line):
            safe_write(err, "merge-pr: gate: " + line)
        else:
            safe_write(err, "merge-pr: finding: digest_line_unexpected\n")
        return 0
    if code in (2, 4):
        return code
    safe_write(err, f"merge-pr: finding: gate_exit_unexpected {code}\n")
    return 4


def check(args, rest, *, records, transport, store_check, out, err, relay, buffer):
    """Read-only: the gate's check, then the decisions guard; no write-ahead, no merge call."""
    expected = f"would-merge {args.url} head={args.sha}\n"
    try:
        code = RG.gate.check(["check", *rest], records=records, gh=transport,
                             store_check=store_check, out=buffer, err=relay,
                             ci_stage=merge_pr_stage8.stage_ci)
        if code != 0:
            if code != 2:
                safe_write(err, f"merge-pr: finding: gate_exit_unexpected {code}\n")
            return 2
        if buffer.getvalue() != expected:
            safe_write(err, "merge-pr: finding: check_line_unexpected\n")
            return 2
        records.bound_decisions(RG.records.merge_key(args.pr.key, args.pr.number, args.sha))
    except RG.refusal.Refusal as exc:
        safe_write(err, exc.line() + "\n")
        return 2
    except Exception as exc:
        safe_write(err, f"internal_error: {type(exc).__name__}: {exc}\n")
        return 2
    safe_write(out, expected)
    return 0


def main(argv=None):
    code = run(sys.argv[1:] if argv is None else argv, environ=os.environ,
               gh=RG.gh.GhTransport(shutil.which("gh")), store_check=RG.store.StoreCheck.shipped(),
               out=sys.stdout, err=sys.stderr)
    # Never let Python's shutdown flush change a confirmed exit to 120.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(code)


if __name__ == "__main__":
    main()
