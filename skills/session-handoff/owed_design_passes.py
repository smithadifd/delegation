#!/usr/bin/env python3
"""List the design passes a wave still owes Sol, one NEEDS-YOU line each.

A design-tier row dispatched on a standing design-exception grant with a
single-family pass promises a later Sol design pass.
`skills/orchestrate/design_tier.py gate` records that promise in the
round record `<scratch>/dispatch/<ROW>.design`. The close runs this report
over the wave scratch so the promise is not forgotten:

    owed_design_passes.py --scratch WAVE_SCRATCH

Every regular file `WAVE_SCRATCH/dispatch/*.design` is read with
`design_tier.read_record`; a symlink or a non-regular entry is not followed
and prints its own line. A record whose owed marker is set prints one line

    NEEDS-YOU: <ROW>: Sol design pass owed (owner substitution <GRANT-ID>@<EVENT>); ...

unless the receipt store the record names holds a `diff-<ROW>-sol-r<N>/review-run.json`
(or legacy `diff-sol-r<N>/review-run.json`) that `design_tier.check_receipt` accepts as the row's design pass for the
record's scope digest, with no substitution (so only the second family
passes): the gate's own decision on symlinks, store, index bytes, later-round
supersession, pull-request receipts, lane, verdict, tier and scope. A
candidate it refuses is named on the printed line. A record, store or index
that cannot be read prints a line naming the row and the reason (never
skipped), because the report exists so an owed pass is not forgotten. A record
without the owed marker prints nothing. The reads and the receipt decision are
`design_tier.py`'s and `review_receipts.py`'s own, loaded from this checkout by
path; nothing is copied. The tier-3 check of the gate (the READY files'
digest) reads the worktree, which this report never reads, so a candidate is
decided as for tier 2. The owed field is the grant id and deciding event
validated by `design_tier.read_record`; this report does not parse owner lines.

The supplied close-evidence declaration supplies the candidate grammar and
lane in one fully validated immutable snapshot; receipt admission stays with
the existing gate.

Exit 0 whenever the report ran (no output when nothing is owed); 2 on a
usage error, such as a scratch that is not a directory.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import stat as _stat
import sys
from pathlib import Path
from typing import Any, Sequence

HERE = Path(__file__).resolve().parent
DESIGN_TIER_PATH = HERE.parents[1] / "skills" / "orchestrate" / "design_tier.py"

_overrides_spec = importlib.util.spec_from_file_location(
    "owed_design_overrides", HERE.parent / "_lib" / "overrides.py"
)
overrides = importlib.util.module_from_spec(_overrides_spec)
sys.modules[_overrides_spec.name] = overrides
_overrides_spec.loader.exec_module(overrides)


class _DeclarationError(OSError):
    def __init__(self, reason: str):
        super().__init__("invalid close-evidence declaration")
        self.reason = reason


def _load_declaration():
    global _DeclarationError
    anchor = Path(__file__).resolve().parent
    path = anchor / "close_evidence_contract.py"
    try:
        if not _stat.S_ISDIR(anchor.lstat().st_mode) or anchor.resolve() != anchor:
            raise _DeclarationError("provenance")
        if not _stat.S_ISREG(path.lstat().st_mode):
            raise _DeclarationError("provenance")
        source = path.read_bytes()
    except _DeclarationError:
        raise
    except FileNotFoundError:
        raise _DeclarationError("missing") from None
    except OSError:
        raise _DeclarationError("unreadable") from None
    spec = importlib.util.spec_from_file_location("_owed_close_evidence", path)
    if spec is None or spec.loader is None:
        raise _DeclarationError("loader")
    module = importlib.util.module_from_spec(spec)
    exec(compile(source, str(path), "exec"), module.__dict__)
    _DeclarationError = module._DeclarationError
    return module._load(overrides.toolkit_override_path("close-evidence.json"))


_declaration_error = None
try:
    _declaration = _load_declaration()
except _DeclarationError as exc:
    if __name__ != "__main__":
        raise
    _declaration_error = exc
else:
    SOL_RECEIPT_RE = _declaration[3]
    _OWED_LANE = _declaration[2]

SUFFIX = ".design"


def load_design_tier() -> Any:
    spec = importlib.util.spec_from_file_location("owed_design_passes_design_tier", DESIGN_TIER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {DESIGN_TIER_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # design_tier's dataclasses look their module up
    try:
        spec.loader.exec_module(module)
    except (Exception, SystemExit) as exc:
        sys.modules.pop(spec.name, None)
        raise RuntimeError(f"cannot load {DESIGN_TIER_PATH}: {exc}") from exc
    return module


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def unreadable(row: str, reason: str) -> str:
    return (
        f"NEEDS-YOU: {row}: design pass record or store unreadable, so its owed Sol pass "
        f"cannot be checked ({_one_line(reason)})"
    )


def sol_pass_accepted(
    dt: Any, scratch: Path, passed: Any, row: str, digest: str
) -> tuple[bool, list[str]]:
    """Whether the store the record names holds a Sol receipt the design-tier
    gate would accept as the row's design pass for the record's scope digest.
    Each Sol receipt the index names is decided by `dt.check_receipt` itself
    (symlinks, store, index bytes, supersession, no pull request, lane, verdict,
    tier, row and scope digest), with no substitution so only the GPT family
    passes. This report has no row-lines file, so the gate runs with empty row
    lines: a harden-only pass (`changes_requested`, no open BUG, one or more
    harden findings) is refused for its unresolved hardens and is not
    accepted here, which fails closed: the owed line stays until a pass the
    gate accepts without Design hardening lines exists. Returns (accepted, the refusals of the candidates that were not).
    Raises dt.Refused when the store or its index cannot be read."""
    reader = dt._review_receipts()
    store = scratch.joinpath(*passed.segments[:-2])
    dt._store_check(store, row)
    try:
        index = reader.read_index(str(store))
    except reader.Refusal as refusal:
        raise dt.Refused(f"store index: {refusal}") from None
    refusals: list[str] = []
    for relative in sorted({relative for _digest, relative in index}):
        shaped = SOL_RECEIPT_RE.match(relative)
        if shaped is None:
            continue
        segments = (*passed.segments[:-2], *relative.split("/"))
        candidate = dt.PassLine(
            "/".join(segments), segments, _OWED_LANE, int(shaped.group("round")), shaped.group("row")
        )
        try:
            dt.check_receipt(row, scratch, candidate, digest, 2, False, "")
        except dt.Refused as refusal:
            refusals.append(_one_line(str(refusal)))
            continue
        return True, refusals
    return False, refusals


def check_record(dt: Any, scratch: Path, path: Path, row: str) -> str | None:
    """The NEEDS-YOU line for one record, or None when nothing is owed."""
    try:
        record = dt.read_record(path, row)
    except dt.Refused as refusal:
        return unreadable(row, str(refusal))
    if record.owed is None:
        return None
    try:
        passed = dt.pass_line(row, f"DESIGN-PASS: {record.rel_path}")
        dt._no_symlink_on(scratch, passed.segments, row)
        accepted, refusals = sol_pass_accepted(dt, scratch, passed, row, record.digest)
        if accepted:
            return None
    except dt.Refused as refusal:
        return unreadable(row, str(refusal))
    why = f"; refused: {' | '.join(refusals)}" if refusals else ""
    return (
        f"NEEDS-YOU: {row}: Sol design pass owed (owner substitution {record.owed}); "
        f"no Sol receipt the design-tier gate accepts for the row is indexed in "
        f"{'/'.join(passed.segments[:-2])}{why}"
    )


def report(scratch: Path) -> list[str]:
    try:
        dt = load_design_tier()
    except RuntimeError as exc:
        return [f"NEEDS-YOU: design passes not checked: {_one_line(str(exc))}"]
    directory = scratch / "dispatch"
    try:
        names = sorted(name for name in os.listdir(directory) if name.endswith(SUFFIX))
    except FileNotFoundError:
        return []
    except OSError as exc:
        return [f"NEEDS-YOU: design passes not checked: {_one_line(f'{directory}: {exc}')}"]
    lines = []
    for name in names:
        row = name[: -len(SUFFIX)]
        if not dt.ROW_RE.fullmatch(row):
            lines.append(unreadable(name, "the file name is not <ROW>.design for a row id"))
            continue
        try:
            line = check_record(dt, scratch, directory / name, row)
        except Exception as exc:  # a crash must not hide an owed pass
            line = unreadable(row, f"{type(exc).__name__}: {exc}")
        if line is not None:
            lines.append(line)
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List owed Sol design passes, one NEEDS-YOU line each.")
    parser.add_argument("--scratch", required=True, help="the wave scratch directory")
    args = parser.parse_args(argv)
    scratch = Path(args.scratch)
    if not scratch.is_dir():
        print(f"owed_design_passes: {scratch} is not a directory", file=sys.stderr)
        return 2
    if _declaration_error is not None:
        print(f"NEEDS-YOU: design passes not checked: {_declaration_error}")
        return 0
    for line in report(scratch):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
