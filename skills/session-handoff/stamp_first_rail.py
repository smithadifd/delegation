#!/usr/bin/env python3
"""Stamp-first write-rail check — the pre-write guard closing the #339
write-ordering defect (§ Session #339 externally-caught error (2)).

Normative sources:
  `<standards>/delegation-loop.md:177` § *Cross-stamp every
    closure* — every place a closed item lives is stamped **in the same
    write**, not only the section the session happened to be reading. That
    line states the SAME-WRITE requirement; it does not state an ORDER
    within it.
  `<roadmaps>/wave-current.md` § Session #339 (the reconstruction
    close) — the seat applied five cross-stamp lines to the working tree
    (`cross-stamps applied: 5` at 21:04:02) and was then blocked by a
    blocking `AskUserQuestion` before it ever drafted the session-ledger
    stamp itself. The SoT sat dirty overnight: cross-stamps present, no
    `## Session #N` entry explaining them — a state a later reader (or a
    SWEEP) cannot make sense of on its own.
  This SKILL.md § *Write-back* (step 6) — the mechanized write-rail checks
    that run on every `--write` close, BEFORE the SoT lands.

This module is the pure-function core of that check: given a unified diff
of the wave-SoT, it decides whether the diff adds cross-stamp-shaped edits
without also adding a new session-ledger stamp header. It calls git
nowhere and reads no file itself — the caller supplies the diff text (the
same `git diff HEAD -- <sot-file>` object every sibling write rail in this
skill already takes), exactly the same division of labor as
`origin_write_rail.py` and `registry_write_rail.py`.

**Why this is a diff-level check, not an order-of-Edit-calls check.** A
unified diff carries no timestamps between hunks — it cannot see which
Edit tool call landed first. What it CAN see is the state this skill is
about to commit: does this diff, taken as a whole, contain cross-stamp
edits with nothing behind them? That question is answerable from the diff
alone, and it is exactly the state a partial, interrupted write leaves
behind (the #339 shape) — so a rail that runs on the diff before every
`--write` commit catches the defect at the one checkpoint every completed
close (or every abandoned one that gets caught by a later SWEEP re-diffing
the dirty tree) actually passes through.

**The cross-stamp detector counts a pattern only when it lands OUTSIDE the
hunk that adds the new stamp header ("only inside a prior section").** A
freshly-drafted `## Session #N` block legitimately uses `DONE-CLOSE` and
strikethrough in its own per-item outcomes table (see any real stamp in
`wave-current.md`, e.g. § Session #339's own `G7 | **DONE-CLOSE**` row) —
that is the new stamp narrating itself, not a cross-stamp into a prior
section, and must never be miscounted as one. `find_cross_stamp_hits`
excludes exactly that case: cross-stamp-shaped `+` lines are hits only
when their own hunk does NOT also add a `## Session #N` header line.

Patterns counted as cross-stamp-shaped (case-sensitive, matching the
`## 3`/`## 4`/queue-row/`Needs-design-first`/`## 5` twin-stamp shapes the
cross-stamp rule targets): the literal token `DONE-CLOSE`; the `✅`
character; a markdown strike-through span `~~...~~`; and a line containing
`cross-stamps applied:` (the seat's own #339 accounting line — a durable
tell that cross-stamping happened this write).

D1 (this row's own build, 2026-09-11): the rail is diff-scoped, not
file-scoped — it decides PASS/FAIL on whichever unified diff it is handed
and is agnostic to which file that diff is against; the caller (this
skill's step 6) is what points it at `roadmaps/wave-current.md`
specifically, the same division every sibling write-rail keeps.
Reversible: a future caller narrowing this to one filename would be a
CLI-flag addition, not a rewrite of the pure core. Blast radius: the pure
functions accept and return in-memory values only.

D2 (this row's own build, 2026-09-11): non-diff input is REFUSED (exit 2),
distinct from a FAIL (exit 1) verdict — mirroring `omp_error_ledger.py`'s
`--allow-path` guard (SWEEP #325: a stdout event stream fed to a
transcript-shaped checker silently under-counted). A checker that treats
unparseable input as "nothing to enforce, PASS" fails open exactly the way
`registry_write_rail.py`'s own docstring warns a broken `git diff`
pipeline can (BO16-review fix: `set -o pipefail` load-bearing for the same
reason) — refusing outright, with a distinct exit code the caller cannot
mistake for a clean PASS, is the safer default here. Reversible: the shape
check (`looks_like_diff`) is a single, narrow function; a caller that
needs to widen or loosen it later touches one function, not the CLI
contract. Blast radius: refusal only ever blocks a `--write` from landing
on unrecognized input — it authors nothing and mutates nothing.

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.
"""

from __future__ import annotations

import importlib.util

import re
import sys
from dataclasses import dataclass
from pathlib import Path

_sot_rows_spec = importlib.util.spec_from_file_location(
    "stamp_first_sot_rows",
    Path(__file__).resolve().parent.parent / "_lib" / "sot_rows.py",
)
_sot_rows = importlib.util.module_from_spec(_sot_rows_spec)
sys.modules[_sot_rows_spec.name] = _sot_rows
_sot_rows_spec.loader.exec_module(_sot_rows)

_STRIKETHROUGH_RE = re.compile(r"~~[^~\n]+~~")
_DONE_CLOSE_TOKEN = "DONE-CLOSE"
_CHECKMARK = "✅"  # ✅
_CROSS_STAMPS_APPLIED_TOKEN = "cross-stamps applied:"


@dataclass(frozen=True)
class HeaderHit:
    """One ADDED line, in one hunk, that opens a new session-ledger stamp
    (`## Session #N` / `### Session #N` / any `#{1,6}` heading level) —
    the new-stamp detector's own hit shape."""

    hunk_index: int
    content: str


@dataclass(frozen=True)
class CrossStampHit:
    """One ADDED line, in a hunk that does NOT also add a new session
    header, matching a cross-stamp-shaped pattern — the cross-stamp
    detector's own hit shape. `pattern` names which pattern matched, for a
    readable violation message."""

    hunk_index: int
    content: str
    pattern: str


@dataclass(frozen=True)
class _Hunk:
    """Internal: one `@@ ... @@` hunk's added (`+`, never `+++`) lines, in
    order, plus its own index in the diff (0-based, in file order)."""

    index: int
    added_lines: tuple[str, ...]


def _split_hunks(diff_text: str) -> list[_Hunk]:
    """Split a unified diff into hunks, collecting each hunk's ADDED lines
    (diff-sign stripped). A new `@@ ... @@` header OR a new `diff --git `
    file-section header starts a fresh hunk — never carries state across a
    file boundary, the same discipline `origin_write_rail.py`'s row-id
    attribution keeps (BN11-review fix 1) and for the same reason: a later
    file's or hunk's content must never inherit an earlier one's
    classification. A `+++ b/<file>` diff-file-header line is never treated
    as an added content line (its own leading `+` is diff plumbing, not a
    hunk's content) — the same `+++`-misread class BO16's review found;
    `registry_write_rail.py` carries the adjacent retained implementation."""
    hunks: list[_Hunk] = []
    current: list[str] | None = None

    def _flush() -> None:
        nonlocal current
        if current is not None:
            hunks.append(_Hunk(index=len(hunks), added_lines=tuple(current)))
        current = None

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            _flush()
            continue
        if line.startswith("@@"):
            _flush()
            current = []
            continue
        if line.startswith("+++ ") or line.startswith("--- "):
            # Diff-file-header lines, never hunk content, regardless of
            # whether a hunk is currently open.
            continue
        if current is None:
            continue
        if line.startswith("+"):
            current.append(line[1:])
    _flush()
    return hunks


def find_new_session_header_hits(diff_text: str) -> list[HeaderHit]:
    """Scan a unified diff for ADDED lines that open a new session-ledger
    stamp (`#{1,6} Session #<N>` — this skill's own heading level for a
    stamp is three `#`s today, but the detector is level-agnostic so a
    future reformat does not silently defeat it). Returns one hit per
    matching added line, tagged with the hunk it was found in."""
    hits: list[HeaderHit] = []
    for hunk in _split_hunks(diff_text):
        for content in hunk.added_lines:
            if next(_sot_rows.iter_session_headers(content), None) is not None:
                hits.append(HeaderHit(hunk_index=hunk.index, content=content))
    return hits


def find_cross_stamp_hits(diff_text: str) -> list[CrossStampHit]:
    """Scan a unified diff for ADDED lines matching a cross-stamp-shaped
    pattern (`DONE-CLOSE`, `✅`, a `~~strike-through~~` span, or a
    `cross-stamps applied:` line), counting a hit ONLY when its own hunk
    does not ALSO add a new session header ("only inside a prior section"
    — see module docstring). A hunk that adds a `## Session #N` header is
    the new stamp narrating itself; any cross-stamp-shaped text inside that
    SAME hunk is part of that narration, not a cross-stamp into a prior
    section, and is never counted here."""
    hunks = _split_hunks(diff_text)
    header_hunk_indices = {h.hunk_index for h in find_new_session_header_hits(diff_text)}

    hits: list[CrossStampHit] = []
    for hunk in hunks:
        if hunk.index in header_hunk_indices:
            continue
        for content in hunk.added_lines:
            if _DONE_CLOSE_TOKEN in content:
                hits.append(CrossStampHit(hunk.index, content, "DONE-CLOSE"))
            elif _CHECKMARK in content:
                hits.append(CrossStampHit(hunk.index, content, "checkmark"))
            elif _STRIKETHROUGH_RE.search(content):
                hits.append(CrossStampHit(hunk.index, content, "strike-through"))
            elif _CROSS_STAMPS_APPLIED_TOKEN in content:
                hits.append(CrossStampHit(hunk.index, content, "cross-stamps applied:"))
    return hits


def check_stamp_first_rail(diff_text: str) -> tuple[bool, list[str]]:
    """The mechanical stamp-first write-rail check. Returns `(passed,
    violations)`; `violations` is empty iff `passed`.

    FAILS when the diff carries at least one cross-stamp hit (a
    prior-section edit — see `find_cross_stamp_hits`) but zero new-header
    hits (`find_new_session_header_hits`): cross-stamps with no stamp
    behind them, the #339 shape. Any other combination passes — including
    a stamp with no cross-stamps (a close closing nothing else), zero of
    both (a diff untouched by either pattern), and a stamp with
    cross-stamps landed anywhere else in the same diff (the same-write
    requirement `delegation-loop.md:177` states; this rail does not
    additionally require hunk-level adjacency between the two — only that
    both are present in the one diff being committed)."""
    cross_hits = find_cross_stamp_hits(diff_text)
    header_hits = find_new_session_header_hits(diff_text)

    if cross_hits and not header_hits:
        violations = [
            f"cross-stamp edit with no new session header in this diff "
            f"(hunk {hit.hunk_index}, pattern {hit.pattern!r}): {hit.content.strip()!r}"
            for hit in cross_hits
        ]
        return (False, violations)
    return (True, [])


def looks_like_diff(text: str) -> bool:
    """Shape check for the CLI's REFUSE gate (D2): an empty/whitespace-only
    string is a legitimate empty diff (nothing changed) and passes this
    check; any other text must carry at least one recognizable unified-diff
    marker (`diff --git `, `@@ `, `--- `, or `+++ `) on some line. Text with
    none of those — prose, a stray transcript excerpt, a config dump — is
    not diff-shaped. Does not itself inspect for NUL bytes; the CLI's own
    binary-decode guard (D2) catches that case ahead of this call."""
    if text.strip() == "":
        return True
    for line in text.splitlines():
        if (
            line.startswith("diff --git ")
            or line.startswith("@@")
            or line.startswith("--- ")
            or line.startswith("+++ ")
        ):
            return True
    return False


def _read_input(diff_file: str) -> tuple[str | None, str | None]:
    """The CLI's one I/O boundary. Returns `(text, refusal_reason)` — exactly
    one is `None`. Reads raw bytes (stdin or the given path) and decodes as
    UTF-8; a decode failure is reported as a refusal rather than raised,
    the same fail-closed-with-a-reason shape `omp_error_ledger.py`'s path
    guard uses."""
    try:
        if diff_file == "-":
            raw = sys.stdin.buffer.read()
        else:
            raw = Path(diff_file).read_bytes()
    except OSError as exc:
        return None, f"could not read input: {exc}"

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, f"input is not valid UTF-8 text (binary garbage): {exc}"

    return text, None


def _main(argv: list[str] | None = None) -> int:
    """CLI entry point, wired the same way as `origin_write_rail.py`'s and
    its siblings, with one addition (D2): a REFUSE outcome distinct from
    FAIL. Reads a unified diff from stdin or a path argument, and:

      - REFUSE (exit 2) when the input cannot be decoded as UTF-8 text, or
        decodes but carries no recognizable diff marker at all (see
        `looks_like_diff`) — non-diff input, never silently treated as a
        clean PASS.
      - FAIL (exit 1) when `check_stamp_first_rail` finds a violation.
      - PASS (exit 0) otherwise.

    A close should STOP on any nonzero exit, exactly as it would on any
    sibling write-rail's — a REFUSE is not a softer failure than a FAIL,
    it is a different one (the input itself, not the SoT content, is
    wrong).
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="stamp_first_rail.py",
        description=(
            "Stamp-first write-rail check: PASS/FAIL/REFUSE a wave-SoT diff "
            "against the rule that cross-stamp edits never land without a "
            "new session-ledger stamp header in the same diff. See this "
            "module's docstring and SKILL.md's 'Write-back' (step 6) "
            "section for the normative rule."
        ),
    )
    parser.add_argument(
        "diff_file",
        nargs="?",
        default="-",
        help=(
            "Path to a unified diff file, or '-' (default) to read stdin — "
            "the same text `git diff HEAD -- <sot-file>` produces."
        ),
    )
    args = parser.parse_args(argv)

    text, refusal_reason = _read_input(args.diff_file)
    if refusal_reason is not None:
        print("REFUSE")
        print(f"  {refusal_reason}")
        return 2
    assert text is not None

    if not looks_like_diff(text):
        print("REFUSE")
        print(
            "  input carries no recognizable diff marker (no 'diff --git ', "
            "'@@ ', '--- ', or '+++ ' line) — refusing to treat non-diff "
            "input as a clean PASS"
        )
        return 2

    passed, violations = check_stamp_first_rail(text)
    print("PASS" if passed else "FAIL")
    for violation in violations:
        print(f"  {violation}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(_main())
