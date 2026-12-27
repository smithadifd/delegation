#!/usr/bin/env python3
"""The design tier a row declares, its floor, and the design-pass gate at dispatch.

`pre_seat_lint.py --at-chart` calls `assess` on each row of a queue (after
the `DESIGN:` block check of `design_block.py`); `scripts/roll-dispatch.sh`
runs `design_tier.py gate` before it creates the row's worktree;
`design_tier.py adopt` records a design pass or standing design exception for
a row with no round record, including one already past round 1;
`design_tier.py rerecord` explicitly replaces an active pass after an approved
amendment. The grammar of row text, the trigger set and the parser set are not stated
again here: `row_paths.py` owns the lexer and the path grammar,
`design_block.py` the `DESIGN:` block, `trigger_patterns()` and
`PARSER_PATTERNS`, `scripts/hardening_debt.py` the `Collision group:` block
and the code-fence rule, and `scripts/review_receipts.py` the receipt store.
Nothing of theirs is copied; each is loaded from this checkout by path.

Signals and the floor
---------------------

The signal vocabulary is closed: `merge-path`, `parser` (computed),
`cached-proof`, `irreversible`, `stacked` (declared only). A path the row
names computes `merge-path` when it names a `MERGE_PATH_PATTERNS` file and
`parser` when it names a `PARSER_PATTERNS` file, matched by
`row_paths.scan`. Which text a site reads:

  - at chart, the row's `Constraints / gate` cell before its `TAG:` suffix;
  - at dispatch, the row-lines file's `Collision group:` block (the line and
    its continuations to a blank line or the next `Key:` line, as
    `hardening_debt.collision_group` reads it). A `Do NOT touch:` line names no signal.

The row is a trigger row (T) when any of its text names a trigger file, as
`design_block.py` reads it. S is the computed signals plus the declared
ones. Floor 0: not T and S empty; floor 1: T and S empty; floor 2: S not
empty. Floor 3 is never computed: the author declares it.

Cell grammar
------------

Logical lines as `row_paths.logical_lines`. At chart, only the last cell of a
table row before its `TAG:` suffix is read; in a row-lines file the whole
file.

    tier-line = bullet? ("DESIGN-TIER:" | "**DESIGN-TIER:**" | "**DESIGN-TIER**:")
                SP* tier (SP* "(" signals ")")?
    tier      = "1" | "2" | "3"
    signals   = signal *(SP* "," SP* signal)      ; from the vocabulary, no repeats
    pass-line = bullet? "DESIGN-PASS:" SP* rel-path
    rel-path  = 1*(segment "/") receipt-dir "/review-run.json"
                ; at least one store segment; segments [A-Za-z0-9._-]+,
                ; parsed by row_paths.parse_path (never "", "." or "..",
                ; no root, no placeholder, no suffix)
    receipt-dir = "diff-" (ROW "-")? ("sol" | "codex" | "claude-empirical") "-r" [1-9][0-9]*
                ; ROW = [A-Za-z0-9][A-Za-z0-9._-]*, parsed anchored at the end;
                ; `scripts/review run --diff --row ROW` writes the row-keyed
                ; form, a run without --row (and every pass written before
                ; the row key) the legacy form with no ROW
    bullet    = ("-" | "*" | "+") SP+

`DESIGN-TIER` and `DESIGN-PASS` are upper case. A line that starts like
either (any case, after a bullet and bold markers) but does not match the
full form is malformed. The tier line is not a `DESIGN:` part, so it ends
the block: it follows the block's last part. Exactly one tier line per
source; the row-lines file and the chart table cell, when both carry one,
must be equal after whitespace normalisation. The pass line belongs to the
row-lines file only; in a chart table cell it is misplaced.

Design dispatch authority is a standing ledger grant, read through a child:

    grant:design-exception:ROW:DIGEST12

`grant_records.design_exception_grant_id` is the only constructor. DIGEST12
is the first twelve lowercase hex characters of the row's current scope
digest. Neither an owner line nor a recorded round-1 decision authorizes a
dispatch. Unset LEDGER_DB, a missing/unsupported plugin or failed store
admission refuses, never falls back to text.

With an approved Claude-family DESIGN-PASS receipt, this grant selects
substitution and a Sol pass remains owed. Without a pass, an exception route
must be named by an exception line outside code fences in the row lines, or
by an existing dispatch record's exception field:

    "Design exception receipts: " rel-path *("," SP rel-path)
    "Design pass exception: " assertion "; receipts " rel-path *("," SP rel-path)

The legacy assertion, date, row and digest grant nothing; the standing ledger
grant is the authority. Each line names at least one receipt, none twice.
Each pointer is checked as a design receipt whatever its verdict. An existing
exception record may continue without an exception line or receipt pointers,
but still requires its deciding event to stand. With neither an exception
line nor an exception record, a missing pass refuses `design_pass_missing`
without loading the grant reader or opening the ledger.

The hardening line (one physical line per harden finding of the design
pass, row-lines file only):

    hardening-line = SP* "Design hardening: " locator " — "
                     ("folded in " commit | "ticket " ticket) SP*
    locator        = repo-path ":" [1-9][0-9]*
    commit         = 7*40 lowercase hex   ; its shape only, never resolved
    ticket         = review_receipts.HARDENING_TICKET

The label is read in any case, as merge-pr reads its `Hardening:` line; the
separator is an em dash (U+2014) with one space each side; repo-path holds
no whitespace and passes `review_receipts.path_problem`. A line that opens
like `Design hardening:` (any case, after optional whitespace, a bullet and
bold markers) but does not match the full form is malformed. A
hardening line is a `Key:` line to `hardening_debt`, so it ends a
`Collision group:` block in both readers.

Scope digest
------------

`scope_digest(text)` is the sha256 of the UTF-8 bytes of these lines of a
row-lines file, in file order, each stripped with whitespace runs collapsed,
joined by `\\n`: every line of the `Collision group:` block, every line of a
`DESIGN:` block (its opener and its part lines), and every tier line. The
pass line, the substitution line, the exception line and every hardening
line are never in it: a hardening line is skipped even inside a `DESIGN:`
block, which stays open across it, so lines added after the pass never make
it stale.

The gate
--------

    design_tier.py gate --row ID --row-lines FILE --scratch DIR --round N
                        --root PATH [--root PATH ...]
                        [--report-record]

`--root` names the worktree, the git common dir and the hand-back dir: the
round record must lie outside each. Exit 0 passes, with its report on
stderr; exit 2 refuses with one stderr line naming the reason; nothing is
created on a refusal. With `--report-record`, a pass that created the round
record also prints one line on stdout,

    "design record " ROW ": created " DEV ":" INO LF

the decimal device and inode of the file the gate wrote and linked at the
record path (read from the open file, not the path), so the caller can tell
the record it created from one another dispatch wrote; a pass that created
none prints nothing on stdout. Without it stdout stays empty. When the
declared tier is 2 or 3, in order:

  1. `design_pass_missing` no pass line; `design_pass_malformed` more than
     one, or the path grammar fails; `design_pass_symlink` a symlink on the
     path from DIR to the receipt. The store is the receipt's grandparent.
  2. `design_pass_store_refused` `review_receipts.py store <store>` refuses.
  3. `design_pass_not_indexed` the index has no (sha256, path) pair for the
     receipt's bytes read now.
  4. `design_pass_superseded` the store holds a later round of the same
     lane (a row-keyed pass line: of the same row and lane, as
     `diff-<ROW>-<lane>-r<N>`; a legacy one: `diff-<lane>-r<N>`), or an
     adjudicated sibling of the named round. A legacy pass line whose
     receipt names a `design_row` is also superseded by any
     `diff-<design_row>-<lane>-r<N>` directory at any round, or its
     `-adjudicated` or `-reparsed` sibling: every row-keyed pass postdates
     every legacy one. Another row's directories never supersede it, and a
     legacy receipt with no readable `design_row` keeps the legacy scan.
  5. `design_pass_not_a_diff` `pr` or `pr_repo` not null; `design_pass_lane`
     a lane outside the accepted family, or not the receipt directory's;
     `design_pass_not_approved` verdict neither `approved` nor
     `changes_requested`, `changes_requested` on a legacy receipt (no
     `severity_rubric`), `open_bugs` not 0, or a `failure` key;
     `design_pass_not_guard` the receipt's resolved review `tier` is not
     `guard`.
  6. `design_pass_unbound` `design_row` or `design_scope_sha256` absent or
     not a string; `design_pass_row_mismatch`; `design_pass_stale` the
     digest is not the row's (round 1) or the recorded one.
  7. The round record `DIR/dispatch/<ROW>.design`: one line

         record = (rel-path | "-") TAB sha256 (TAB "tier" TAB record-tier)?
                  (TAB "sol-design-pass-owed" TAB grant-token
                   | TAB "design-grant" TAB grant-token)? LF
         record-tier = "2" | "3"
         grant-token = grant-id "@" positive-deciding-event-id

     The exception route uses its first evidence receipt, or "-" when none
     is named. Both routes pin the standing grant id and its deciding event.

     The tier field holds the tier the row declared when the record was
     written; the gate and adopt write the record through one writer, which
     always writes the field. A record with no tier field (written before
     the record carried one) reads as tier 2. A tier field that is present
     but holds anything other than `2` or `3` refuses as
     `design_record_tier_malformed`, never read as a default; any other
     shape refuses as `design_record_malformed`.
     Round 1 with no record writes it exclusively, after every check
     (`design_record_unwritable`). Before that write the row's `DESIGN:`
     block must pass `design_block.py`'s `design_refusal`, the check the
     brief renderer runs, on the row-lines file: its refusal (`design_path_unparsed`,
     `design_block_misplaced`, `design_block_missing`,
     `design_block_unknown_part`, `design_block_incomplete`) is the gate's
     and nothing is written, so a row the renderer refuses never leaves a
     record behind. The gate and adopt never replace a record; explicit
     rerecording is described below. The one remover is `scripts/roll-dispatch.sh`,
     which takes back the round-1 record its own gate call created when that
     dispatch stops before its brief is written. A record that exists is read
     (`design_record_malformed`, `design_record_tier_malformed`) and its
     path must equal the pass line, with no `design-grant` field
     (`design_record_mismatch`); round 1 also requires its digest to equal
     the row's (`design_pass_stale`). Round N > 1 needs it
     (`design_record_missing`, whose text names `adopt` below as the
     recovery). Grant routes always re-read the current scope and grant;
     an old token never substitutes for that read. Once a record exists, a declared
     tier below the recorded tier (or none) refuses as
     `design_tier_below_record` rather than skipping the pass or the tier
     3 check below; an equal or higher tier passes.
  8. Tier 3: `design_pass_no_ready` the receipt's `changed_files_sha256` is
     not `files_digest` of `designs/<ROW>/design.md` and
     `designs/<ROW>/READY.md`.
  9. The hardening lines, after check 8 and before the record is written.
     The harden findings are the receipt's `findings` entries with cell
     `harden` plus its carried-open `hardened_carried` entries, as
     `review_receipts.rubric_harden` reads them, each distinct (file, line,
     description) counted once; a legacy receipt has none. Lines are matched
     to findings as `review_receipts.refuse_unhardened` matches merge-pr's
     `Hardening:` lines: one line per finding, on the finding's file:line
     exactly, so two findings at one locator need two lines; nits need
     none. All refusals are printed at once, one per line:
     `design_hardening_malformed: <ROW> <line>` a line that opens the label
     and fails the grammar (these refuse before any matching);
     `design_pass_harden_unresolved: <ROW> <path>:<line>` a harden finding
     no line resolves, on a `changes_requested` receipt only;
     `design_hardening_unmatched: <ROW> <path>:<line>` a well-formed line
     with no harden finding left to take it (a line at a nit's locator is
     one). An `approved` receipt needs no line per harden, but any hardening
     line it carries is still checked here. The pass report prints each
     matched line verbatim.

With a standing exception grant, after the record reading of check 7,
in place of checks 1 to 8:

  E1. `design_exception_with_pass` an exception record also names a pass.
  E2. `design_exception_not_granted` names the grant id and ledger code when
      it is not standing. A record's token must still decide that grant;
      withdrawal, a new election or changed scope refuses
      `design_exception_stale`. Every read passes StoreCheck.shipped admission.
  E3. `design_exception_receipt` the first named receipt that fails one of
      these, the message naming its path and the failing check: no symlink
      on its path, its store and its index (checks 1 to 3); `pr` and
      `pr_repo` null and resolved tier `guard` (check 5); `design_row` the
      row and `design_scope_sha256` a string (check 6's binding only: a
      receipt is bound to the scope its pass reviewed, which may be older
      than the row's; the ledger grant's id binds the exception to the
      row's current scope); every finding list it holds (`findings`,
      `hardened_carried`, `nits_carried`, `blocks_carried`) well formed as
      the receipt reader reads it, with no entry whose tags could not be
      read (`cell_reason` `untagged` or `tag_invalid`); at tier 3, check 8.
      Its verdict, lane, round and later rounds are not read, and check 9
      does not run: the exception route reads no `Design hardening:` line,
      neither its grammar nor its match, and requires none for a harden
      finding.
  E4. The gate prints `design pass exception (owner)` with its grant token and,
      round 1 with no record, writes the record as check 7 does (after the
      same `DESIGN:` block check), with the `design-grant` field. Only adopt
      writes a missing record for a row already past round 1; its exception
      route uses this same writer after E1 to E4 and the block check, from
      one row-lines read and a standing ledger grant binding that read's
      scope digest. With a
      `Files (collision group):` line, the digest binds only the `DESIGN:`
      block and `DESIGN-TIER:` line: that file-list label does not match
      hardening_debt's `GROUP_LINE`, so the grant does not bind that list.

Before those: `design_tier_missing`, `design_tier_malformed`,
`design_tier_below_floor`, `design_path_unparsed`, then
`design_block_unknown_part` (a `DESIGN:` block in the row-lines file holds a
list-bullet label that is not one of its four parts before all four are named,
as `design_block.py`'s `unknown_part_refusal` reads it; checked on every row,
whatever its tier, so the scope digest never covers half a block),
`design_exception_stale`, `design_tier_input_unreadable`,
and `design_tier_patterns_unreadable` when a module above cannot be loaded.

Adopt
-----

    design_tier.py adopt --row ID --row-lines FILE --scratch DIR
                         --root PATH [--root PATH ...]

For a row with no record, including one already past round 1: writes
`DIR/dispatch/<ROW>.design` from the receipt the row-lines file's pass line
names, or from its exception receipts and standing ledger grant when there
is no pass line, so the row's next round passes check 7. A pass line wins
when both lines are present, as at a round-1 gate. `--root` is the gate's.
Exit 0 writes the record, with its report on stderr; exit 2 refuses with one
stderr line naming the reason, and nothing is written. Adopt reads the row
lines once and proves, checks and records that text and its one digest
through the gate's own functions, as a round 1 gate:

  - the `--row`, `--root` and row-lines input checks, the tier rules of
    `assess` and `design_block_unknown_part` (the names under "Before those"
    above);
  - `design_adopt_tier_missing` the row lines declare no tier 2 or 3 (no
    tier line, or tier 1);
  - `design_record_unconfined` as the gate;
  - `design_adopt_record_exists` a record (or any entry, a symlink
    included) is already at the record path: adopt never replaces one,
    whatever it holds, before any grant read;
  - with a pass line, the live ledger grant for a Claude-family pass, then
    checks 1 to 6, 8 and 9 against the row's current digest;
  - without a pass line, named exception receipts select E1 to E4 and the
    `DESIGN:` block check through `_exception_gate`; a missing, withdrawn
    or digest-mismatched grant refuses, and an unreadable ledger refuses
    `records_unavailable`. Neither line refuses `design_pass_missing`
    before any ledger read;
  - the record, created exclusively as at round 1 by the gate's own record
    writer, with the tier the row lines declare in its tier field
    (`design_record_unwritable`, also when another writer created it after
    the check above).

Rerecord
--------

    design_tier.py rerecord --row ID --row-lines FILE --scratch DIR
                            --root PATH [--root PATH ...]

The row lines explicitly name the amendment pass, bound to this design row
and the current scope digest. "Latest" is a constraint, never a selector:
the ordinary receipt checks still refuse a superseded pass. Adopt remains
missing-record-only, and ordinary dispatch never upgrades an active record.

Rerecord takes the dispatch's existing nonblocking row flock, without writing
its holder line or removing its lock file (`design_record_busy`). It requires
an existing readable, confined pass record (`design_record_missing`, the
record reader's refusals, or `design_record_mismatch` for an exception record).
A declared tier below the recorded tier refuses `design_tier_below_record`.
An equal or older pass round refuses `design_pass_not_newer` before scanning
successors. The amendment must be strictly `approved`, with zero open bugs
and no failure key (`design_pass_not_approved`); harden-only approval is not
enough here. All normal pass checks apply against the current scope.

Each authenticated prior-receipt edge must stay in the same store, row and
lane and go back exactly one round until it reaches the active pass's current
verified reading (`design_pass_chain_broken`). Link grammar is exactly
`{"receipt": "<receipt-dir>/review-run.json", "sha256": "<64 lowercase hex>"}`;
the directory may carry a verified adjudicated, reparsed or settled suffix.
Every pointer's bytes must be indexed and its reading current. The new pass
must explicitly count, carry an integer cap count, and have no uncounted
reason; every edge increments its predecessor's cap by its counted flag
(`design_pass_count_invalid`). Historical receipts lacking count fields retain
the runner's legacy convention: all earlier rounds counted.

A scope-bound grant is rechecked against its original deciding event; rerecord
never refreshes a grant or clears an owed pass (`design_exception_stale` for
a changed scope on that route). After all validation, the shared writer stages
in the confined record directory, compares the original record bytes
(`design_record_changed`), then atomically replaces the record
(`design_record_unwritable`, with the stage removed on failure). Earlier receipts
and index entries are never written. Concurrent dispatches and rerecords use
the same lock; a noncooperating record writer is caught by the byte comparison.
A stop before replacement leaves the old record active; after replacement the
new pass is active and an identical rerun refuses `design_pass_not_newer`.


A row's
`Files (collision group):` line does not match hardening_debt's `GROUP_LINE`:
in that form the scope digest binds only the `DESIGN:` block and
`DESIGN-TIER:` line, not the row's file list.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
DESIGN_BLOCK_PATH = HERE / "design_block.py"
HARDENING_DEBT_PATH = REPO_ROOT / "scripts" / "hardening_debt.py"
ROW_BASE_PATH = REPO_ROOT / "scripts" / "row_base.py"
REVIEW_RECEIPTS_PATH = REPO_ROOT / "scripts" / "review_receipts.py"

COMPUTED_SIGNALS = ("merge-path", "parser")
DECLARED_SIGNALS = ("cached-proof", "irreversible", "stacked")
SIGNALS = COMPUTED_SIGNALS + DECLARED_SIGNALS

# Merge-path code: every entry is also a GUARD_PATTERNS entry (a records test
# holds that), so this set can only narrow the guard set, never widen it.
MERGE_PATH_PATTERNS = (
    "scripts/review",
    "scripts/review_receipts.py",
    "scripts/receipt-lane-folders.txt",
    "guard-paths.json",
    "guard-paths.d/**",
    "scripts/merge-pr.sh",
    "scripts/merge_pr_decisions.py",
    "scripts/roll-land.sh",
    "scripts/apply-reviewed-patch.sh",
    "scripts/apply_reviewed_patch.py",
    "scripts/train-pr.sh",
    "scripts/train_pr.py",
    "scripts/base_in_head.py",
    "scripts/check-patched-tree.sh",
    "scripts/check_patched_tree.py",
    "scripts/ff-push.sh",
    "jobs/ai-coding-tasks/merge_tick.py",
    "jobs/ai-coding-tasks/merge_grant.py",
    "skills/work/work_loop.py",
    "scripts/loop_adapter.py",
)

# The GPT family, as scripts/review's SOL_RECEIPT_LANES: a --lane sol run
# that fell back to Codex records lane codex.
GPT_LANES = frozenset({"sol", "codex"})
# The Claude family, accepted only under a standing, scope-bound ledger grant.
CLAUDE_LANES = frozenset({"claude-empirical"})

ROW_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ROUND_RE = re.compile(r"[1-9][0-9]*")
SHA256_RE = re.compile(r"[0-9a-f]{64}")

_BULLET = r"(?:[-*+][ \t]+)?"
# An opener is any spelling of the label and its colon, in any case: a line
# that opens like a tier or pass line but is not the full form
# refuses as malformed rather than passing as prose.
_TIER_OPENER_RE = re.compile(
    r"^" + _BULLET + r"\**[ \t]*design[-_ ]tier[ \t]*\**[ \t]*:", re.IGNORECASE
)
_TIER_RE = re.compile(
    r"^" + _BULLET
    + r"(?:DESIGN-TIER:|\*\*DESIGN-TIER:\*\*|\*\*DESIGN-TIER\*\*:)[ \t]*(?P<tier>[123])"
    + r"(?:[ \t]*\((?P<signals>[^()]*)\))?$"
)
_PASS_OPENER_RE = re.compile(
    r"^" + _BULLET + r"\**[ \t]*design[-_ ]pass[ \t]*\**[ \t]*:", re.IGNORECASE
)
_PASS_RE = re.compile(r"^" + _BULLET + r"DESIGN-PASS:[ \t]*(?P<path>\S+)$")
# A `Design hardening:` line resolves one harden finding of the design pass:
# `Design hardening: <path>:<line> — folded in <commit>` or
# `Design hardening: <path>:<line> — ticket <ID>`. The prefix is read in any
# case, as merge-pr reads its Hardening line; the commit is 7 to 40 lowercase
# hex, checked for its shape only. The opener is wider than the form so a near
# miss refuses as malformed rather than reading as prose.
_HARDENING_OPENER_RE = re.compile(
    r"^[ \t]*" + _BULLET + r"\**[ \t]*design[-_ ]hardening[ \t]*\**[ \t]*:", re.IGNORECASE
)
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_RECEIPT_DIR_RE = re.compile(
    r"^diff-(?:(?P<row>[A-Za-z0-9][A-Za-z0-9._-]*)-)?"
    r"(?P<lane>sol|codex|claude-empirical)-r(?P<round>[1-9][0-9]*)$"
)
RECEIPT_NAME = "review-run.json"
OWED = "sol-design-pass-owed"
EXCEPTION_FIELD = "design-grant"
TIER_FIELD = "tier"
# The tiers a record holds: one is written only at tier 2 or 3.
RECORD_TIERS = ("2", "3")
# A record written before the record carried a tier field.
LEGACY_RECORD_TIER = 2
_GRANT_TOKEN = r"grant:design-exception:[A-Za-z0-9][A-Za-z0-9._-]*:[0-9a-f]{12}@[1-9][0-9]*"
_RECORD_RE = re.compile(
    r"^(?P<path>[^\t\n]+)\t(?P<sha>[0-9a-f]{64})"
    r"(?:\t" + TIER_FIELD + r"\t(?P<tier>[^\t\n]*))?"
    r"(?:\t(?P<owed>" + OWED + r")\t(?P<line>" + _GRANT_TOKEN + r")"
    r"|\t" + EXCEPTION_FIELD + r"\t(?P<exception>" + _GRANT_TOKEN + r"))?\n$"
)
_RECORD_MAX = 4096
SUBSTITUTION_NOTE = "single-family design pass (owner substitution)"
EXCEPTION_NOTE = "design pass exception (owner)"
# The receipt lists the reader parses as finding entries.
FINDING_LISTS = ("findings", "hardened_carried", "nits_carried", "blocks_carried")


class DesignTierError(RuntimeError):
    """A module the tier rule reads could not be loaded."""


class Refused(Exception):
    """A named refusal; args[0] is the one line printed."""


# --- the modules this rule reads, by path ------------------------------------


def _load(name: str, path: Path) -> Any:
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise DesignTierError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # dataclasses look the module up while building
        spec.loader.exec_module(module)
    except DesignTierError:
        raise
    except (Exception, SystemExit) as exc:  # any load failure refuses, an exit at import too
        sys.modules.pop(name, None)
        raise DesignTierError(f"cannot load {path}: {exc}") from exc
    return module


@lru_cache(maxsize=1)
def _design_block() -> Any:
    return _load("design_tier_design_block", DESIGN_BLOCK_PATH)


def _wrap(call: Any) -> Any:
    block = _design_block()
    try:
        return call(block)
    except block.DesignBlockError as exc:
        raise DesignTierError(str(exc)) from exc


def _row_paths() -> Any:
    return _wrap(lambda block: block._row_paths())


def _review_receipts() -> Any:
    return _wrap(lambda block: block._review_receipts())


def _trigger_patterns() -> tuple[str, ...]:
    return _wrap(lambda block: block.trigger_patterns())


@lru_cache(maxsize=1)
def _hardening_debt() -> Any:
    return _load("design_tier_hardening_debt", HARDENING_DEBT_PATH)


@lru_cache(maxsize=1)
def _row_base() -> Any:
    return _load("design_tier_row_base", ROW_BASE_PATH)


def parser_patterns() -> tuple[str, ...]:
    return tuple(_design_block().PARSER_PATTERNS)


# --- text --------------------------------------------------------------------


def _norm(line: str) -> str:
    return " ".join(line.split())


def collision_group_lines(text: str) -> list[int]:
    """The indices of the physical lines of the `Collision group:` block(s),
    read by hardening_debt's `GROUP_LINE` and `KEY_LINE`, the way its
    `collision_group` reads them: a `Design hardening:` line is a Key line, so
    it ends a block like any other, and the two readers give one group."""
    debt = _hardening_debt()
    indices: list[int] = []
    active = False
    for index, line in enumerate(text.splitlines()):
        if debt.GROUP_LINE.match(line):
            active = True
            indices.append(index)
            continue
        if active:
            if not line.strip() or debt.KEY_LINE.match(line):
                active = False
                continue
            indices.append(index)
    return indices


def _tier_opener(line: str) -> bool:
    return _TIER_OPENER_RE.match(line) is not None


def scope_lines(text: str) -> list[str]:
    """The lines `scope_digest` covers, normalised, in file order.

    A `Design hardening:` line is left out, so adding one after the pass never
    makes the pass stale. The skip is per logical line: only the logical line
    that opens like `Design hardening:` is dropped, and anything after a `<br>`
    on the same physical line is read like any other logical line, as `assess`
    and the other logical-line readers read it. The DESIGN block a hardening
    line sits inside stays open across it. A well-formed hardening line is a
    Key line, so it never falls inside a collision group."""
    block = _design_block()
    rows = _row_paths()
    group = set(collision_group_lines(text))
    out: list[str] = []
    in_block = False
    for index, physical in enumerate(text.splitlines()):
        if index in group:
            out.append(_norm(physical))
            in_block = False
            continue
        for line in rows.logical_lines(physical):
            if _HARDENING_OPENER_RE.match(line):
                continue
            if block._is_opener(line):
                out.append(_norm(line))
                in_block = True
                continue
            if in_block and block._part_line(line) is not None:
                out.append(_norm(line))
                continue
            in_block = False
            if _tier_opener(line):
                out.append(_norm(line))
    return out


def scope_digest(text: str) -> str:
    """sha256 hex of the row's collision group, DESIGN: block and tier line."""
    return hashlib.sha256("\n".join(scope_lines(text)).encode("utf-8")).hexdigest()


def _inside_cell(cell: str) -> str:
    """A table row's last cell before its TAG: suffix."""
    boundary = _design_block()._TAG_BOUNDARY_RE.search(cell)
    return cell if boundary is None else cell[: boundary.start()]


# --- the tier ----------------------------------------------------------------


@dataclass
class Tier:
    row: str
    declared: int | None = None
    declared_signals: tuple[str, ...] = ()
    floor: int = 0
    signals: list[str] = field(default_factory=list)  # S, vocabulary order
    evidence: list[str] = field(default_factory=list)  # why the floor is what it is
    tier_line: str | None = None

    def line(self) -> str:
        declared = "none" if self.declared is None else str(self.declared)
        signals = ", ".join(self.signals) if self.signals else "none"
        text = f"design tier {self.row}: declared {declared}, floor {self.floor}, signals {signals}"
        if self.declared == 3:
            text += "; tier 3: design seat"
        return text


def _parse_tier_line(row: str, line: str) -> tuple[int, tuple[str, ...]]:
    match = _TIER_RE.match(line)
    if match is None:
        raise Refused(
            f"design_tier_malformed: {row} (not `DESIGN-TIER: <1|2|3> [(<signal>, ...)]`: {line!r})"
        )
    signals: list[str] = []
    if match.group("signals") is not None:
        for raw in match.group("signals").split(","):
            signal = raw.strip()
            if not signal:
                raise Refused(f"design_tier_malformed: {row} (empty signal in {line!r})")
            if signal == "hot-file":
                raise Refused(
                    f"design_tier_malformed: {row} (hot-file is live GitHub state, not a tier signal)"
                )
            if signal not in SIGNALS:
                raise Refused(
                    f"design_tier_malformed: {row} (signal {signal!r} is not one of {', '.join(SIGNALS)})"
                )
            if signal in signals:
                raise Refused(f"design_tier_malformed: {row} (signal {signal!r} named twice)")
            signals.append(signal)
    return int(match.group("tier")), tuple(signals)


def _source_tier(row: str, lines: Sequence[str]) -> str | None:
    found = [line for line in lines if _tier_opener(line)]
    if len(found) > 1:
        raise Refused(f"design_tier_malformed: {row} (more than one DESIGN-TIER: line)")
    return found[0] if found else None


def _scan(text: str, patterns: tuple[str, ...]) -> Any:
    block = _design_block()
    return _row_paths().scan(text, patterns, block._excluded_for)


def _signals_in(text: str, found: dict[str, list[str]]) -> None:
    for signal, patterns in (("merge-path", MERGE_PATH_PATTERNS), ("parser", parser_patterns())):
        for piece, pattern in _scan(text, patterns).triggers:
            found.setdefault(signal, []).append(f"{signal}={piece}→{pattern}")


def assess(
    row: str,
    text: str = "",
    *,
    table_rows: Sequence[Sequence[str]] = (),
    contract_text: str = "",
) -> Tier:
    """The row's declared tier, floor and signals, or Refused.

    `text` is a row-lines file (dispatch); `table_rows` the row's chart table
    lines as cells; `contract_text` its `contract: v3` block (chart). Raises
    DesignTierError when a module cannot be loaded.
    """
    rows = _row_paths()
    patterns = _trigger_patterns()
    triggers: list[str] = []
    sources = [text, *(cell for cells in table_rows for cell in cells), contract_text]
    for source in sources:
        if not source:
            continue
        result = _scan(source, patterns)
        if result.refusals:
            first = result.refusals[0]
            raise Refused(f"design_path_unparsed: {row} (token '{first.piece}': {first.reason})")
        triggers.extend(f"trigger={piece}→{pattern}" for piece, pattern in result.triggers)

    # Where the tier and pass lines may sit.
    cell_tiers: list[str] = []
    for cells in table_rows:
        if not cells:
            continue
        inside = _inside_cell(cells[-1])
        outside = [*cells[:-1], cells[-1][len(inside):]]
        for cell in (inside, *outside):
            for line in rows.logical_lines(cell):
                if _PASS_OPENER_RE.match(line):
                    raise Refused(
                        f"design_pass_misplaced: {row} (a DESIGN-PASS: line names a seat path; "
                        "it goes in the row-lines file, never a SoT cell)"
                    )
        for cell in outside:
            if any(_tier_opener(line) for line in rows.logical_lines(cell)):
                raise Refused(
                    f"design_tier_malformed: {row} (DESIGN-TIER: belongs in the Constraints / gate "
                    "cell before TAG:)"
                )
        line = _source_tier(row, rows.logical_lines(inside))
        if line is not None:
            cell_tiers.append(line)
    file_tier = _source_tier(row, rows.logical_lines(text)) if text else None
    declared_lines = ([file_tier] if file_tier is not None else []) + cell_tiers
    normalised = list(dict.fromkeys(_norm(line) for line in declared_lines))
    if len(normalised) > 1:
        raise Refused(
            f"design_tier_conflict: {row} ({' vs '.join(repr(line) for line in normalised)})"
        )
    tier = Tier(row)
    if declared_lines:
        tier.tier_line = declared_lines[0]
        for line in declared_lines:
            tier.declared, tier.declared_signals = _parse_tier_line(row, line)

    # Computed signals: the collision group at dispatch, the cell at chart.
    found: dict[str, list[str]] = {}
    if text:
        lines = text.splitlines()
        group = "\n".join(lines[index] for index in collision_group_lines(text))
        if group:
            _signals_in(group, found)
    for cells in table_rows:
        if cells:
            _signals_in(_inside_cell(cells[-1]), found)
    for signal in tier.declared_signals:
        found.setdefault(signal, []).append(f"{signal}=declared")
    tier.signals = [signal for signal in SIGNALS if signal in found]
    if tier.signals:
        tier.floor = 2
        tier.evidence = [item for signal in tier.signals for item in dict.fromkeys(found[signal])]
    elif triggers:
        tier.floor = 1
        tier.evidence = list(dict.fromkeys(triggers))
    if tier.declared is None:
        if tier.floor > 0:
            raise Refused(
                f"design_tier_missing: {row} (floor {tier.floor}: {', '.join(tier.evidence)}; "
                f"add DESIGN-TIER: {tier.floor} after the DESIGN: block)"
            )
    elif tier.declared < tier.floor:
        raise Refused(
            f"design_tier_below_floor: {row} (declared {tier.declared}, floor {tier.floor}: "
            f"{', '.join(tier.evidence)})"
        )
    return tier


def chart_result(
    row: str, table_rows: Sequence[Sequence[str]], contract_text: str = ""
) -> tuple[str, str | None]:
    """(the line the chart lint prints, the refusal or None) for one row."""
    try:
        tier = assess(row, table_rows=table_rows, contract_text=contract_text)
    except Refused as refusal:
        return f"design tier {row}: refused", str(refusal)
    return tier.line(), None


# --- the ledger grant ---------------------------------------------------------


@dataclass(frozen=True)
class Substitution:
    line: str  # grant id@deciding event, never an owner assertion
    digest: str


@lru_cache(maxsize=1)
def _grant_records() -> Any:
    return _load("design_grant_records", HERE / "grant_records.py")


def _grant_proof(row: str, digest: str, recorded: str | None = None) -> str:
    client = _grant_records()
    grant_id = client.design_exception_grant_id(row, digest)
    try:
        proof = client.request("design", row=row, digest=digest)
    except client.Refused as exc:
        if recorded is not None and str(exc).startswith("design_exception_not_granted:"):
            raise Refused(f"design_exception_stale: {row} ({grant_id}: {exc})") from None
        raise Refused(str(exc)) from None
    token = f"{proof['grant_id']}@{proof['deciding_event_id']}"
    if recorded is not None and token != recorded:
        raise Refused(f"design_exception_stale: {row} ({recorded} no longer decides {grant_id})")
    return token


# --- the pass line and its receipt ---------------------------------------------


@dataclass(frozen=True)
class PassLine:
    rel_path: str
    segments: tuple[str, ...]
    lane: str  # the receipt directory's lane
    round: int
    row: str | None = None  # the receipt directory's row; None on a legacy directory


def _pass_lines(text: str) -> list[str]:
    """The logical lines that open like a DESIGN-PASS: line."""
    return [line for line in _row_paths().logical_lines(text) if _PASS_OPENER_RE.match(line)]


def _receipt_path(row: str, value: str, name: str) -> PassLine:
    """A receipt path in the rel-path grammar, or Refused as `name`."""
    rows = _row_paths()
    token = rows.parse_path(value)
    if isinstance(token, rows.Refusal):
        raise Refused(f"{name}: {row} ({value!r}: {token.reason})")
    if "=" in value or token.absolute or token.directory or token.suffix:
        raise Refused(
            f"{name}: {row} ({value!r}: a path relative to the dispatch scratch, "
            "with no root, assignment, trailing / or suffix)"
        )
    segments = tuple(token.segments)
    for segment in segments:
        if not _SEGMENT_RE.match(segment):
            raise Refused(
                f"{name}: {row} ({value!r}: segment {segment!r} outside "
                "[A-Za-z0-9._-]; a receipt path is concrete, never a glob or placeholder)"
            )
    directory = _RECEIPT_DIR_RE.match(segments[-2]) if len(segments) >= 3 else None
    if len(segments) < 3 or segments[-1] != RECEIPT_NAME or directory is None:
        raise Refused(
            f"{name}: {row} ({value!r}: <store>/diff-[<ROW>-]<sol|codex|claude-empirical>-r<N>/"
            f"{RECEIPT_NAME})"
        )
    return PassLine(
        value, segments, directory.group("lane"), int(directory.group("round")), directory.group("row")
    )


def pass_line(row: str, text: str) -> PassLine:
    found = _pass_lines(text)
    if not found:
        raise Refused(f"design_pass_missing: {row} (a tier 2 or 3 row needs a DESIGN-PASS: line)")
    if len(found) > 1:
        raise Refused(f"design_pass_malformed: {row} (more than one DESIGN-PASS: line)")
    match = _PASS_RE.match(found[0])
    if match is None:
        raise Refused(f"design_pass_malformed: {row} (not `DESIGN-PASS: <rel-path>`: {found[0]!r})")
    return _receipt_path(row, match.group("path"), "design_pass_malformed")


# --- exception evidence pointers (not owner authority) ------------------------


@dataclass(frozen=True)
class DesignException:
    line: str  # grant id@deciding event
    digest: str
    reason: str
    receipts: tuple[PassLine, ...]


def exception_receipts(row: str, text: str) -> tuple[PassLine, ...]:
    """Name an exception route and its evidence, never its authority.

    `Design exception receipts: <path>[, <path>...]` and legacy
    `Design pass exception: ...; receipts <path>[, <path>...]` lines outside
    code fences name the route. Each line requires a nonempty pointer list.
    Legacy owner, date, row and digest assertions are neither read nor trusted;
    the standing ledger grant is the authority. An existing exception record
    may continue without a line or pointers.
    """
    fence = _hardening_debt().Fence()
    result: list[PassLine] = []
    for physical in text.splitlines():
        if fence.feed(physical) != "text":
            continue
        for line in _row_paths().logical_lines(physical):
            if line.startswith("Design exception receipts: "):
                pointers = line[len("Design exception receipts: "):]
            elif line.startswith("Design pass exception: ") and "; receipts " in line:
                pointers = line.rsplit("; receipts ", 1)[1]
            else:
                continue
            for value in pointers.split(", "):
                named = _receipt_path(row, value, "design_exception_receipt")
                if named in result:
                    raise Refused(f"design_exception_receipt: {row} ({value!r} is named twice)")
                result.append(named)
    return tuple(result)


def _no_symlink_on(scratch: Path, segments: Sequence[str], row: str) -> Path:
    """The receipt's path; refuses a symlink anywhere from DIR down. A missing
    component stops the walk: the store check or the index check names it."""
    current = scratch
    for segment in segments:
        current = current / segment
        try:
            status = os.lstat(current)
        except OSError:
            break
        if stat.S_ISLNK(status.st_mode):
            raise Refused(f"design_pass_symlink: {row} ({current} is a symlink)")
    return current


def _read_no_follow(path: Path, limit: int | None = None) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
        chunks = []
        size = 0
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if limit is not None and size > limit:
                raise OSError("too large")
    finally:
        os.close(fd)
    return b"".join(chunks)


def _store_check(store: Path, row: str) -> None:
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(REVIEW_RECEIPTS_PATH), "store", str(store)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused(f"design_pass_store_refused: {row} (the store reader did not run: {exc})") from None
    if done.returncode != 0:
        reason = (done.stdout.strip() or done.stderr.strip() or f"exit {done.returncode}").splitlines()[0]
        raise Refused(f"design_pass_store_refused: {row} ({reason})")


@dataclass(frozen=True)
class HardeningLine:
    text: str
    path: str
    line: int


def hardening_lines(row: str, text: str) -> list[HardeningLine]:
    """The row lines' `Design hardening:` lines, in order; Refused naming every
    line that opens the label and fails the grammar."""
    reader = _review_receipts()
    form = re.compile(
        r"^[ \t]*(?i:Design hardening:) (?P<path>\S+):(?P<line>[1-9][0-9]*) — "
        r"(?:folded in (?P<commit>[0-9a-f]{7,40})|ticket (?:%s))[ \t]*$" % reader.HARDENING_TICKET
    )
    found: list[HardeningLine] = []
    malformed: list[str] = []
    for physical in text.splitlines():
        if _HARDENING_OPENER_RE.match(physical) is None:
            continue
        match = form.match(physical)
        if match is None or reader.path_problem(match.group("path")) is not None:
            malformed.append(physical)
            continue
        found.append(HardeningLine(physical, match.group("path"), int(match.group("line"))))
    if malformed:
        raise Refused(
            "\n".join(f"design_hardening_malformed: {row} {line.strip()}" for line in malformed)
        )
    return found


def check_hardening(
    row: str, receipt_path: str, document: dict, text: str, approved: bool
) -> tuple[str, ...]:
    """Every harden finding on the receipt is resolved by exactly one
    `Design hardening:` line, and every line resolves one harden finding.

    Returns the matched lines, verbatim. `approved` receipts need no line per
    harden (they dispatch as before) but a line still has to name a harden.
    """
    reader = _review_receipts()
    lines = hardening_lines(row, text)
    if approved and not lines:
        return ()
    entries: list[dict] = []
    if "severity_rubric" in document:
        try:
            harden = reader.rubric_harden(receipt_path, document, 0)
        except reader.Refusal as refusal:
            raise Refused(f"design_pass_store_refused: {row} ({refusal})") from None
        seen: set = set()
        for entry in harden or []:
            key = (entry["file"], entry["line"], entry["description"])
            if key not in seen:
                seen.add(key)
                entries.append(entry)
    available: dict = {}
    for line in lines:
        place = (line.path, line.line)
        available[place] = available.get(place, 0) + 1
    locators = [[(entry["file"], entry["line"])] if entry["file"] is not None else [] for entry in entries]
    missing, holders = reader.assign_hardening_lines(locators, available)
    refusals: list[str] = []
    if not approved:
        for index in missing:
            refusals.append(
                f"design_pass_harden_unresolved: {row} {reader.entry_locator(entries[index])}"
            )
    taken: dict = {}
    matched: list[HardeningLine] = []
    for line in lines:
        place = (line.path, line.line)
        taken[place] = taken.get(place, 0) + 1
        if taken[place] <= len(holders[place]):
            matched.append(line)
        else:
            refusals.append(f"design_hardening_unmatched: {row} {line.path}:{line.line}")
    if refusals:
        raise Refused("\n".join(refusals))
    return tuple(line.text for line in matched)


@dataclass
class Receipt:
    document: dict
    lane: str
    hardening: tuple[str, ...] = ()


def _indexed_receipt(row: str, scratch: Path, segments: Sequence[str]) -> tuple[Path, Path, bytes]:
    """Checks 1 (symlinks) to 3 on the receipt at `segments` under DIR:
    its store, its path and its bytes read now."""
    reader = _review_receipts()
    _no_symlink_on(scratch, segments, row)
    store = scratch.joinpath(*segments[:-2])
    _store_check(store, row)
    receipt = store / segments[-2] / segments[-1]
    try:
        data = _read_no_follow(receipt)
    except OSError as exc:
        raise Refused(f"design_pass_not_indexed: {row} ({receipt} unreadable: {exc})") from None
    relative = f"{segments[-2]}/{segments[-1]}"
    try:
        index = reader.read_index(str(store))
    except reader.Refusal as refusal:
        raise Refused(f"design_pass_store_refused: {row} ({refusal})") from None
    if (hashlib.sha256(data).hexdigest(), relative) not in index:
        raise Refused(
            f"design_pass_not_indexed: {row} (the store index names no receipt with these bytes at {relative})"
        )
    return store, receipt, data


def _receipt_object(row: str, receipt: Path, data: bytes) -> dict:
    try:
        document = json.loads(data.decode("utf-8"))
    except ValueError:
        raise Refused(f"design_pass_store_refused: {row} ({receipt} is not JSON)") from None
    if not isinstance(document, dict):
        raise Refused(f"design_pass_store_refused: {row} ({receipt} is not a JSON object)")
    return document


def _check_a_diff(row: str, document: dict) -> None:
    if document.get("pr") is not None or document.get("pr_repo") is not None:
        raise Refused(f"design_pass_not_a_diff: {row} (the receipt reviewed a pull request, not a design patch)")


def _check_guard_tier(row: str, document: dict) -> None:
    if document.get("tier") != "guard":
        raise Refused(
            f"design_pass_not_guard: {row} (the receipt's review tier is {document.get('tier')!r}, "
            f"class claimed {document.get('class_claimed')!r}; a design pass is reviewed at tier "
            "guard: run it with --class guard or with no class claim)"
        )


def _bound_digest(row: str, document: dict) -> str:
    """The scope digest the receipt is bound to, once it names this row."""
    bound_row = document.get("design_row")
    bound_digest = document.get("design_scope_sha256")
    if not isinstance(bound_row, str) or not isinstance(bound_digest, str):
        raise Refused(
            f"design_pass_unbound: {row} (the receipt names no row; rerun the pass with "
            "scripts/review run --row <ID> --row-lines <file>)"
        )
    if bound_row != row:
        raise Refused(f"design_pass_row_mismatch: {row} (the receipt is for {bound_row})")
    return bound_digest


def _check_ready(row: str, document: dict) -> None:
    ready = _review_receipts().files_digest([f"designs/{row}/design.md", f"designs/{row}/READY.md"])
    if document.get("changed_files_sha256") != ready:
        raise Refused(
            f"design_pass_no_ready: {row} (a tier 3 pass reviews exactly designs/{row}/design.md "
            f"and designs/{row}/READY.md)"
        )


def _read_in_place(
    row: str, store: Path, receipt: Path, document: dict, *, require_current: bool = False,
) -> tuple[Path, dict]:
    """The receipt the store reader reads in the pass line's receipt's place, and its
    document: a verified settled sibling or equal-digest reparse of it
    (review_receipts.read_in_place), or the receipt itself. A receipt the reader
    names as carried from a reading a reparse replaced refuses design_pass_reparse_stale.
    Chain pointers also refuse a skipped reading with no selected replacement."""
    reader = _review_receipts()
    try:
        found = reader.collect(str(store))
        base = os.path.realpath(store)
        skipped, siblings, stale = reader.read_in_place(base, found)
    except reader.Refusal as refusal:
        raise Refused(f"design_pass_store_refused: {row} ({refusal})") from None
    documents = dict(found)
    original = os.path.join(base, receipt.parent.name, receipt.name)
    selected = original
    if original in skipped:
        settled = os.path.join(base, f"{receipt.parent.name}{reader.SETTLED_SUFFIX}", receipt.name)
        reparsed = os.path.join(base, f"{receipt.parent.name}{reader.REPARSED_SUFFIX}", receipt.name)
        if settled in siblings and settled not in skipped:
            selected = settled
        elif reparsed in documents and reparsed not in skipped:
            selected = reparsed
    if selected in stale:
        raise Refused(
            f"design_pass_reparse_stale: {row} ({selected} was carried from a reading a reparse "
            "replaced; reparse it)"
        )
    if selected == original:
        if require_current and original in skipped:
            raise Refused(f"design_pass_chain_broken: {row} (prior receipt reading was superseded)")
        return receipt, document
    chosen = documents[selected]
    if not isinstance(chosen, dict):
        raise Refused(f"design_pass_store_refused: {row} ({selected} is not a JSON object)")
    return Path(selected), chosen


_ROW_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _row_keyed_successors(passed: PassLine, data: bytes) -> re.Pattern[str] | None:
    """For a legacy pass line, the directory names of its receipt's row's
    row-keyed passes on the same lane, at any round, with the suffixes the
    store reader allows: every row-keyed pass postdates every legacy one, so
    each supersedes the legacy pass. The row is the pinned receipt's
    `design_row`, never the dispatched row. None for a row-keyed pass line,
    and for a legacy receipt that is not a JSON object or names no row id:
    that keeps the legacy-only scan, and checks 5 and 6 refuse it as before."""
    if passed.row is not None:
        return None
    try:
        document = json.loads(data.decode("utf-8"))
    except ValueError:
        return None
    design_row = document.get("design_row") if isinstance(document, dict) else None
    if not isinstance(design_row, str) or _ROW_ID_RE.fullmatch(design_row) is None:
        return None
    reader = _review_receipts()
    return re.compile(
        f"diff-{re.escape(design_row)}-{re.escape(passed.lane)}-r[1-9][0-9]*"
        f"(?:{re.escape(reader.ADJUDICATED_SUFFIX)}|{re.escape(reader.REPARSED_SUFFIX)})?"
    )


def check_receipt(
    row: str,
    scratch: Path,
    passed: PassLine,
    digest: str,
    tier: int,
    substituted: bool,
    text: str,
    *,
    approved_only: bool = False,
) -> Receipt:
    """Checks 1 (symlinks) to 6 and 8 on the pass line's receipt, then the
    hardening check against the row lines `text`."""
    reader = _review_receipts()
    store, receipt, data = _indexed_receipt(row, scratch, passed.segments)
    # Check 4 scans the pass's own chain: a row-keyed pass line its row and
    # lane, a legacy one its lane plus its receipt's row's row-keyed passes,
    # so another row's later round never supersedes this row's pass.
    prefix = f"diff-{passed.lane}-r" if passed.row is None else f"diff-{passed.row}-{passed.lane}-r"
    successors = _row_keyed_successors(passed, data)
    try:
        names = os.listdir(store)
    except OSError as exc:
        raise Refused(f"design_pass_store_refused: {row} ({store}: {exc})") from None
    reading = None
    for name in sorted(names):
        # Siblings change a round's reading, never its round number.
        if name.endswith(reader.SETTLED_SUFFIX):
            continue
        later = name.startswith(prefix) and name[len(prefix):].isdigit() and int(name[len(prefix):]) > passed.round
        if successors is not None and successors.fullmatch(name) is not None:
            later = True
        if name == f"{passed.segments[-2]}{reader.ADJUDICATED_SUFFIX}":
            settled_directory = f"{passed.segments[-2]}{reader.SETTLED_SUFFIX}"
            if settled_directory in names:
                document = _receipt_object(row, receipt, data)
                reading = _read_in_place(row, store, receipt, document)
                # Only a verified settlement replaces the adjudication too.
                if reading[0].parent.name == settled_directory:
                    continue
        if later or name == f"{passed.segments[-2]}{reader.ADJUDICATED_SUFFIX}":
            raise Refused(f"design_pass_superseded: {row} (the store holds {name})")
    # Checks 5 and 6 read what the store reader reads in its place.
    if reading is None:
        document = _receipt_object(row, receipt, data)
        reading = _read_in_place(row, store, receipt, document)
    receipt, document = reading
    _check_a_diff(row, document)
    lane = document.get("lane")
    directory_family = CLAUDE_LANES if passed.lane in CLAUDE_LANES else GPT_LANES
    accepted = GPT_LANES | (CLAUDE_LANES if substituted else frozenset())
    if lane not in directory_family or lane not in accepted:
        detail = (
            "the design pass is GPT family (sol or codex) unless a scope-bound ledger "
            "design-exception grant stands"
        )
        if lane not in directory_family:
            detail = f"the receipt directory is {passed.segments[-2]}"
        raise Refused(f"design_pass_lane: {row} (lane {lane!r}; {detail})")
    verdict = document.get("verdict")
    # A harden-only pass is `changes_requested` with no open BUG; a legacy
    # receipt (no severity_rubric) has no harden entries to line, so only
    # `approved` passes it.
    if (
        verdict not in ("approved", "changes_requested")
        or (verdict != "approved" and "severity_rubric" not in document)
        or document.get("open_bugs") != 0
        or "failure" in document
        or (approved_only and verdict != "approved")
    ):
        raise Refused(
            f"design_pass_not_approved: {row} (verdict {document.get('verdict')!r}, open_bugs "
            f"{document.get('open_bugs')!r}{', failure' if 'failure' in document else ''})"
        )
    _check_guard_tier(row, document)
    bound_digest = _bound_digest(row, document)
    if bound_digest != digest:
        raise Refused(
            f"design_pass_stale: {row} (the receipt reviewed scope {bound_digest[:12]}, the row is {digest[:12]})"
        )
    if tier == 3:
        _check_ready(row, document)
    hardening = check_hardening(row, str(receipt), document, text, verdict == "approved")
    return Receipt(document, lane, hardening)


def _check_entries(row: str, document: dict) -> None:
    """Every finding list the receipt holds parses as the reader reads it,
    and no entry is a finding whose tags could not be read."""
    reader = _review_receipts()
    for name in FINDING_LISTS:
        if name not in document:
            continue
        entries = document[name]
        problem = reader.findings_problem(entries, name)
        if problem is None:
            for position, entry in enumerate(entries):
                if entry.get("cell_reason") in reader.UNPARSEABLE_REASONS:
                    problem = f"{name}[{position}] cell_reason={entry.get('cell_reason')!r}"
                    break
        if problem is not None:
            raise Refused(f"unparseable_entries: {row} ({problem})")


def check_exception_receipts(row: str, scratch: Path, exception: DesignException, tier: int) -> None:
    """Check E3 on each evidence receipt the exception names."""
    for named in exception.receipts:
        try:
            store, receipt, data = _indexed_receipt(row, scratch, named.segments)
            document = _receipt_object(row, receipt, data)
            # E3 reads what the store reader reads in the named receipt's place.
            receipt, document = _read_in_place(row, store, receipt, document)
            _check_a_diff(row, document)
            _check_guard_tier(row, document)
            _bound_digest(row, document)
            _check_entries(row, document)
            if tier == 3:
                _check_ready(row, document)
        except Refused as refusal:
            raise Refused(f"design_exception_receipt: {row} ({named.rel_path}: {refusal})") from None


# --- the round record ------------------------------------------------------------


@dataclass(frozen=True)
class Record:
    rel_path: str
    digest: str
    owed: str | None  # grant id@event, when a Sol pass is owed
    tier: int  # the tier declared when the record was written
    exception: str | None = None  # grant id@event on the exception route


def read_record(path: Path, row: str) -> Record:
    try:
        data = _read_no_follow(path, _RECORD_MAX)
    except OSError:
        raise Refused(f"design_record_malformed: {row} ({path} is not a readable regular file)") from None
    return _parse_record(path, row, data)


def _parse_record(path: Path, row: str, data: bytes) -> Record:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(f"design_record_malformed: {row} ({path} is not a readable regular file)") from None
    match = _RECORD_RE.match(text)
    if match is None:
        raise Refused(
            f"design_record_malformed: {row} ({path} must hold <rel-path>\\t<sha256> on one line)"
        )
    raw_tier = match.group("tier")
    if raw_tier is None:
        tier = LEGACY_RECORD_TIER
    elif raw_tier in RECORD_TIERS:
        tier = int(raw_tier)
    else:
        raise Refused(
            f"design_record_tier_malformed: {row} ({path} has tier field {raw_tier!r}; a record "
            f"holds tier {' or '.join(RECORD_TIERS)})"
        )
    return Record(match.group("path"), match.group("sha"), match.group("line"), tier, match.group("exception"))


def write_record(path: Path, record: Record, row: str, *, expected: bytes | None = None) -> str:
    """Publish a record; only rerecord supplies original bytes for replacement.
    Return the device/inode identity read from the staged file descriptor."""
    line = f"{record.rel_path}\t{record.digest}\t{TIER_FIELD}\t{record.tier}"
    if record.owed is not None:
        line += f"\t{OWED}\t{record.owed}"
    if record.exception is not None:
        line += f"\t{EXCEPTION_FIELD}\t{record.exception}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
                written = os.fstat(handle.fileno())
            if expected is None:
                os.link(tmp, path)
            else:
                try:
                    unchanged = _read_no_follow(path, _RECORD_MAX) == expected
                except OSError:
                    unchanged = False
                if not unchanged:
                    raise Refused(f"design_record_changed: {row} ({path} changed before replacement)")
                os.replace(tmp, path)
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass  # Atomic replacement consumed the staging name.
    except OSError as exc:
        raise Refused(f"design_record_unwritable: {row} (could not create {path}: {exc})") from None
    return f"{written.st_dev}:{written.st_ino}"


# --- the gate ------------------------------------------------------------------


def _check_row(row: str) -> None:
    if ROW_RE.fullmatch(row) is None:
        raise Refused(f"design_tier_input_unreadable: --row {row!r} is not [A-Za-z0-9][A-Za-z0-9._-]*")


def _read_row_lines(row: str, row_lines: Path, roots: Sequence[str]) -> str:
    """The row-lines text, once the lane roots are named."""
    if not roots:
        raise Refused(f"design_tier_input_unreadable: {row} (no --root names the lane roots)")
    try:
        return _read_no_follow(row_lines).decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise Refused(f"design_tier_input_unreadable: {row} ({row_lines}: {exc})") from None


def _check_confined(row: str, record_path: Path, scratch: Path, roots: Sequence[str]) -> None:
    if not _row_base()._confined(str(record_path), str(scratch), list(roots)):
        raise Refused(
            f"design_record_unconfined: {row} ({record_path} is not a dispatch record outside "
            "the worktree, git common dir and hand-back dir)"
        )




def _exception_gate(
    row: str,
    text: str,
    scratch_real: Path,
    record_path: Path,
    record: Record | None,
    fresh: str,
    round_n: str,
    tier: int,
    exception: DesignException,
    table_rows: Sequence[Sequence[str]] = (),
    created: list[str] | None = None,
) -> list[str]:
    """Checks E1 to E4 on a live ledger grant; names a written record in `created`."""
    if _pass_lines(text):
        raise Refused(
            f"design_exception_with_pass: {row} (the row lines hold both a DESIGN-PASS: line and an "
            "exception record; a row takes one route)"
        )
    if record is not None:
        if record.exception != exception.line:
            recorded = "a design pass" if record.exception is None else "another deciding event"
            raise Refused(
                f"design_record_mismatch: {row} (the record names {recorded}, not {exception.line})"
            )
        if round_n == "1" and record.digest != fresh:
            raise Refused(
                f"design_exception_stale: {row} (the record pins scope {record.digest[:12]}, the row is {fresh[:12]})"
            )
    check_exception_receipts(row, scratch_real, exception, tier)
    if record is None:
        _check_block(row, text, table_rows)
        first = exception.receipts[0].rel_path if exception.receipts else "-"
        made = write_record(record_path, Record(first, fresh, None, tier, exception.line), row)
        if created is not None:
            created.append(made)
    receipts = ", ".join(named.rel_path for named in exception.receipts)
    return [
        f"design pass {row}: {EXCEPTION_NOTE} ({exception.reason}); receipts {receipts}",
    ]


def _new_record(
    passed: PassLine, digest: str, receipt: Receipt, sub: Substitution | None, tier: int
) -> Record:
    """The record a row with none gets once its receipt passed, at the tier
    the row declares now."""
    owed = sub.line if receipt.lane in CLAUDE_LANES and sub is not None else None
    return Record(passed.rel_path, digest, owed, tier)


def _pass_report(row: str, passed: PassLine, receipt: Receipt) -> list[str]:
    report = [f"design pass {row}: {passed.rel_path} (lane {receipt.lane}, round {passed.round})"]
    if receipt.lane in CLAUDE_LANES:
        report.append(f"design pass {row}: {SUBSTITUTION_NOTE}; a Sol design pass is owed")
    report.extend(f"design pass {row}: {line.strip()}" for line in receipt.hardening)
    return report


def _check_block(row: str, text: str, table_rows: Sequence[Sequence[str]]) -> None:
    """Refuse, before a round record is written, a row whose `DESIGN:` block
    the brief renderer refuses: design_block.py's `design_refusal` on the
    row-lines file and any table rows given, as scripts/mk-builder-brief.py
    runs it."""
    refusal = _wrap(lambda block: block.design_refusal(row, text, table_rows=table_rows))
    if refusal is not None:
        raise Refused(refusal)


def _check_parts(text: str, table_rows: Sequence[Sequence[str]] = ()) -> None:
    """Refuse a `DESIGN:` block that holds an unknown part before its four
    parts are named (design_block.py's `unknown_part_refusal`), on every row,
    before the scope digest reads the block."""
    refusal = _wrap(lambda block: block.unknown_part_refusal(text, table_rows=table_rows))
    if refusal is not None:
        raise Refused(refusal)


def gate(
    row: str,
    row_lines: Path,
    scratch: Path,
    round_n: str,
    roots: Sequence[str],
    created: list[str] | None = None,
) -> list[str]:
    """The report lines of a passing dispatch, or Refused. Writes the round
    record (round 1, tier 2 or 3, no record yet) after every check, and
    appends its `<dev>:<ino>` to `created` when given."""
    _check_row(row)
    if ROUND_RE.fullmatch(round_n) is None:
        raise Refused(f"design_tier_input_unreadable: {row} (--round {round_n!r} is not a positive integer)")
    text = _read_row_lines(row, row_lines, roots)
    tier = assess(row, text)
    report = [tier.line()]
    _check_parts(text)
    fresh = scope_digest(text)
    scratch_real = Path(os.path.realpath(scratch))
    record_path = scratch_real / "dispatch" / f"{row}.design"
    record: Record | None = None
    needs_pass = tier.declared is not None and tier.declared >= 2
    if needs_pass or os.path.lexists(record_path):
        _check_confined(row, record_path, scratch, roots)
        if os.path.lexists(record_path):
            record = read_record(record_path, row)
        elif round_n != "1":
            raise Refused(
                f"design_record_missing: {row} (round {round_n} finds no {record_path}; only round 1 "
                "records the design pass; for a row first dispatched before the gate recorded it, run "
                f"design_tier.py adopt --scratch DIR --row {row} --row-lines FILE --root PATH ... on its "
                "approved design-pass receipt, then dispatch again)"
            )
    if record is not None and (tier.declared is None or tier.declared < record.tier):
        declared = "none" if tier.declared is None else str(tier.declared)
        raise Refused(
            f"design_tier_below_record: {row} (declared {declared}; {record_path} records a tier "
            f"{record.tier} design pass, so every later dispatch of the row declares tier "
            f"{record.tier} or more and names that pass)"
        )
    digest = record.digest if record is not None else fresh
    sub = None
    exception = None
    if not needs_pass:
        return report
    passed_lines = _pass_lines(text)
    if record is not None and record.exception is not None and passed_lines:
        raise Refused(f"design_exception_with_pass: {row} (an exception record also names a pass)")
    if not passed_lines:
        receipts = exception_receipts(row, text)
        if not receipts and (record is None or record.exception is None):
            raise Refused(f"design_pass_missing: {row} (a tier 2 or 3 row needs a DESIGN-PASS: line)")
        token = _grant_proof(row, fresh, record.exception if record is not None else None)
        exception = DesignException(token, fresh, token, receipts)
    else:
        candidate = pass_line(row, text)
        if candidate.lane in CLAUDE_LANES or (record is not None and record.owed is not None):
            token = _grant_proof(row, fresh, record.owed if record is not None else None)
            sub = Substitution(token, fresh)
    if exception is not None:
        return report + _exception_gate(
            row, text, scratch_real, record_path, record, fresh, round_n, tier.declared, exception,
            created=created,
        )
    passed = pass_line(row, text)
    if record is not None:
        if record.exception is not None:
            raise Refused(
                f"design_record_mismatch: {row} (the record names an exception grant, the row "
                f"lines the pass line {passed.rel_path})"
            )
        if record.rel_path != passed.rel_path:
            raise Refused(
                f"design_record_mismatch: {row} (the record names {record.rel_path}, the pass line "
                f"{passed.rel_path})"
            )
        if round_n == "1" and record.digest != fresh:
            raise Refused(
                f"design_pass_stale: {row} (the record pins scope {record.digest[:12]}, the row is {fresh[:12]})"
            )
    substituted = sub is not None
    receipt = check_receipt(row, scratch_real, passed, digest, tier.declared, substituted, text)
    if record is None:
        _check_block(row, text, ())
        made = write_record(record_path, _new_record(passed, fresh, receipt, sub, tier.declared), row)
        if created is not None:
            created.append(made)
    return report + _pass_report(row, passed, receipt)


def adopt(row: str, row_lines: Path, scratch: Path, roots: Sequence[str]) -> list[str]:
    """The report lines of an adopted design pass or exception, or Refused.
    Writes the round record of a tier 2 or 3 row that has none through the
    gate's checks; never replaces a record."""
    _check_row(row)
    text = _read_row_lines(row, row_lines, roots)
    tier = assess(row, text)
    report = [tier.line()]
    _check_parts(text)
    if tier.declared is None or tier.declared < 2:
        declared = "none" if tier.declared is None else str(tier.declared)
        raise Refused(
            f"design_adopt_tier_missing: {row} (declared {declared}; adopt records a tier 2 or 3 "
            "design pass, so the row lines declare DESIGN-TIER: 2 or 3)"
        )
    fresh = scope_digest(text)
    scratch_real = Path(os.path.realpath(scratch))
    record_path = scratch_real / "dispatch" / f"{row}.design"
    _check_confined(row, record_path, scratch, roots)
    if os.path.lexists(record_path):
        raise Refused(
            f"design_adopt_record_exists: {row} ({record_path} exists; adopt never replaces a "
            "record, and the gate reads the one there)"
        )
    if not _pass_lines(text):
        receipts = exception_receipts(row, text)
        if receipts:
            token = _grant_proof(row, fresh)
            exception = DesignException(token, fresh, token, receipts)
            report += _exception_gate(
                row, text, scratch_real, record_path, record=None, fresh=fresh,
                round_n="1", tier=tier.declared, exception=exception, table_rows=(),
            )
            return report + [f"design record {row}: adopted {record_path}"]
    sub = None
    passed = pass_line(row, text)
    if passed.lane in CLAUDE_LANES:
        sub = Substitution(_grant_proof(row, fresh), fresh)
    receipt = check_receipt(row, scratch_real, passed, fresh, tier.declared, sub is not None, text)
    write_record(record_path, _new_record(passed, fresh, receipt, sub, tier.declared), row)
    return report + _pass_report(row, passed, receipt) + [f"design record {row}: adopted {record_path}"]


def _rerecord_chain(
    row: str, scratch: Path, active: PassLine, passed: PassLine, receipt: Receipt,
) -> None:
    """Authenticate every round and cap edge back to the active reading."""
    broken = f"design_pass_chain_broken: {row}"
    invalid = f"design_pass_count_invalid: {row}"
    if active.segments[:-2] != passed.segments[:-2] or active.lane != passed.lane:
        raise Refused(f"{broken} (another store or lane)")
    store, old_path, old_data = _indexed_receipt(row, scratch, active.segments)
    old_path, _ = _read_in_place(row, store, old_path, _receipt_object(row, old_path, old_data))
    _, _, old_data = _indexed_receipt(
        row, scratch, (*active.segments[:-2], old_path.parent.name, RECEIPT_NAME),
    )
    target = {"receipt": f"{old_path.parent.name}/{RECEIPT_NAME}",
              "sha256": hashlib.sha256(old_data).hexdigest()}
    document = receipt.document
    round_n = passed.round
    if document.get("counts_toward_cap") is not True or "cap_rounds" not in document:
        raise Refused(f"{invalid} (the amendment must explicitly count toward the cap)")
    while True:
        if (type(document.get("round")) is not int or document["round"] != round_n
                or document.get("design_row") != row or document.get("lane") != receipt.lane):
            raise Refused(f"{broken} (round, row or lane differs)")
        counted = document.get("counts_toward_cap", True)
        cap = document.get("cap_rounds", round_n)
        if (type(counted) is not bool or type(cap) is not int or not 1 <= cap <= round_n
                or (counted and "uncounted_reason" in document)):
            raise Refused(f"{invalid} (invalid count metadata at round {round_n})")
        prior = document.get("prior_receipt")
        if (not isinstance(prior, dict) or set(prior) != {"receipt", "sha256"}
                or not isinstance(prior["receipt"], str) or not isinstance(prior["sha256"], str)
                or SHA256_RE.fullmatch(prior["sha256"]) is None):
            raise Refused(f"{broken} (missing or malformed prior-receipt link)")
        pieces = prior["receipt"].split("/")
        reader = _review_receipts()
        suffix = f"(?:{reader.ADJUDICATED_SUFFIX}|{reader.REPARSED_SUFFIX}|{reader.SETTLED_SUFFIX})?"
        directory = re.fullmatch(_RECEIPT_DIR_RE.pattern.removesuffix("$") + suffix, pieces[0])
        if (len(pieces) != 2 or pieces[1] != RECEIPT_NAME or directory is None
                or directory.group("lane") != passed.lane or directory.group("row") not in (None, row)
                or int(directory.group("round")) != round_n - 1):
            raise Refused(f"{broken} (prior receipt is not the preceding round in this row and lane)")
        try:
            _, path, data = _indexed_receipt(row, scratch, (*passed.segments[:-2], *pieces))
            previous = _receipt_object(row, path, data)
            selected, _ = _read_in_place(row, store, path, previous, require_current=True)
        except Refused as exc:
            raise Refused(f"{broken} ({exc})") from None
        if hashlib.sha256(data).hexdigest() != prior["sha256"] or selected != path:
            raise Refused(f"{broken} (prior receipt bytes or reading differ)")
        previous_round = previous.get("round")
        previous_cap = previous.get("cap_rounds", previous_round)
        if (type(previous_round) is not int or previous_round != round_n - 1
                or previous.get("design_row") != row or previous.get("lane") != receipt.lane):
            raise Refused(f"{broken} (each edge must stay in this row and lane and go back one round)")
        if type(previous_cap) is not int or not 1 <= previous_cap <= previous_round or cap != previous_cap + counted:
            raise Refused(f"{invalid} (cap progression differs at round {round_n})")
        if prior == target:
            if previous_round != active.round:
                raise Refused(f"{broken} (active receipt round differs)")
            return
        if previous_round <= active.round:
            raise Refused(f"{broken} (the chain does not reach the active pass)")
        document, round_n = previous, previous_round


def rerecord(row: str, row_lines: Path, scratch: Path, roots: Sequence[str]) -> list[str]:
    """Explicitly publish an approved, counted amendment under the dispatch lock."""
    _check_row(row)
    text = _read_row_lines(row, row_lines, roots)
    scratch_real = Path(os.path.realpath(scratch))
    record_path = scratch_real / "dispatch" / f"{row}.design"
    _check_confined(row, record_path, scratch, roots)
    if not os.path.lexists(record_path):
        raise Refused(f"design_record_missing: {row} ({record_path}; rerecord needs an active pass)")
    lock = record_path.with_suffix(".lock")
    fd = None
    try:
        try:
            fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held = os.fstat(fd)
            named = os.stat(lock, follow_symlinks=False)
            if not stat.S_ISREG(held.st_mode) or (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino):
                raise OSError("row lock identity differs")
        except OSError as exc:
            raise Refused(f"design_record_busy: {row} ({lock}: {exc})") from None
        try:
            original = _read_no_follow(record_path, _RECORD_MAX)
        except OSError:
            raise Refused(f"design_record_malformed: {row} ({record_path} is not a readable regular file)") from None
        record = _parse_record(record_path, row, original)
        tier_line = _source_tier(row, _row_paths().logical_lines(text))
        declared = _parse_tier_line(row, tier_line)[0] if tier_line is not None else None
        if declared is None or declared < record.tier:
            raise Refused(f"design_tier_below_record: {row} (declared {declared}; recorded {record.tier})")
        tier = assess(row, text)
        _check_parts(text)
        _check_block(row, text, ())
        if record.exception is not None:
            raise Refused(f"design_record_mismatch: {row} (rerecord needs an active design pass, not an exception)")
        active = _receipt_path(row, record.rel_path, "design_record_malformed")
        passed = pass_line(row, text)
        if passed.round <= active.round:
            raise Refused(f"design_pass_not_newer: {row} (round {passed.round}; active round {active.round})")
        digest = scope_digest(text)
        sub = None
        if passed.lane in CLAUDE_LANES or record.owed is not None:
            sub = Substitution(_grant_proof(row, digest, record.owed), digest)
        receipt = check_receipt(
            row, scratch_real, passed, digest, tier.declared, sub is not None, text, approved_only=True,
        )
        _rerecord_chain(row, scratch_real, active, passed, receipt)
        try:
            named = os.stat(lock, follow_symlinks=False)
            if (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino):
                raise OSError("row lock identity changed")
        except OSError as exc:
            raise Refused(f"design_record_busy: {row} ({lock}: {exc})") from None
        replacement = _new_record(passed, digest, receipt, sub, tier.declared)
        if record.owed is not None:
            replacement = Record(replacement.rel_path, digest, record.owed, tier.declared)
        write_record(record_path, replacement, row, expected=original)
        return [tier.line()] + _pass_report(row, passed, receipt) + [f"design record {row}: rerecorded {record_path}"]
    finally:
        if fd is not None:
            os.close(fd)


def main(argv: Sequence[str] | None = None) -> int:
    # The modules it loads sit in the toolkit checkout, which may be a
    # worktree a later check holds clean: no bytecode is written beside them.
    sys.dont_write_bytecode = True
    parser = argparse.ArgumentParser(description="the design-tier gate, adopt and rerecord")
    sub = parser.add_subparsers(dest="command", required=True)
    gate_parser = sub.add_parser("gate")
    gate_parser.add_argument("--row", required=True)
    gate_parser.add_argument("--row-lines", required=True)
    gate_parser.add_argument("--scratch", required=True)
    gate_parser.add_argument("--round", required=True)
    gate_parser.add_argument("--root", action="append", required=True)
    gate_parser.add_argument("--report-record", action="store_true")
    for command in ("adopt", "rerecord"):
        command_parser = sub.add_parser(command)
        command_parser.add_argument("--row", required=True)
        command_parser.add_argument("--row-lines", required=True)
        command_parser.add_argument("--scratch", required=True)
        command_parser.add_argument("--root", action="append", required=True)
    args = parser.parse_args(argv)
    created: list[str] = []
    try:
        if args.command in ("adopt", "rerecord"):
            operation = adopt if args.command == "adopt" else rerecord
            lines = operation(args.row, Path(args.row_lines), Path(args.scratch), args.root)
        else:
            lines = gate(
                args.row,
                Path(args.row_lines),
                Path(args.scratch),
                args.round,
                args.root,
                created,
            )
    except Refused as refusal:
        print(str(refusal), file=sys.stderr)
        return 2
    except DesignTierError as exc:
        print(f"design_tier_patterns_unreadable: {exc}", file=sys.stderr)
        return 2
    for line in lines:
        print(line, file=sys.stderr)
    if args.command == "gate" and args.report_record:
        for made in created:
            print(f"design record {args.row}: created {made}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
