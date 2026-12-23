#!/usr/bin/env python3
"""The `DESIGN:` block a guard, merge-path, parser, lint, certification or
launch row must carry.

`pre_seat_lint.py --at-chart` and `scripts/mk-builder-brief.py` both call
`design_refusal`. A row whose text names a trigger file never passes chart
lint or renders a builder brief unless it carries one `DESIGN:` block naming
all four parts in `DESIGN_PARTS`, in the place the block belongs. Rows that
name no trigger file are not checked at all, except by `design_tier.py`,
which calls `unknown_part_refusal` on every row it gates (Unknown part,
below).

Observable inputs: the row's text only, as the caller already holds it, in
three kinds of source:

  - row lines: the free text of a row-lines file (`mk-builder-brief
    --row-lines`);
  - table rows: each SoT table line that carries the row id, as its cells
    (`mk-builder-brief --sot`, `pre_seat_lint.py --at-chart`);
  - contract text: the row's `contract: v3` block (`--at-chart`).

The check never reads git state or the environment. Once, at import, it
reads the registration folder `design-triggers.d` beside it for the parser
and launcher names other layers register (Registered names, below); after
that the files it loads are `row_paths.py` beside it, for the path grammar
and the matcher, and `scripts/review_receipts.py`, for the `GUARD_PATTERNS`
constant (its `pattern_match` must also load). The checker rule's one
exclusion is stated below.

Grammar
-------

Logical lines. Each source is split into lines (`str.splitlines`), and each
line is split again at every `<br>`, `<br/>` or `<br />` (any case), so a
block can ride inside one table cell. Each logical line is read with its
surrounding whitespace stripped. Code fences are not special.

Opener. A logical line that is exactly `DESIGN:`, `**DESIGN:**` or
`**DESIGN**:`, optionally after one list bullet (`-`, `*` or `+` and
whitespace). `DESIGN` is upper case. A line with text after `DESIGN:` (the
older one-clause form) is not an opener. A line that ends in one of the three
opener forms after other text, with no letter, digit or `_` right before it
(`... lint change. DESIGN:`, a cell with no `<br>` before the opener), is a
misplaced opener: the opener must start its own logical line.

Parts. Every logical line directly after the opener that is a part line
belongs to the block. A part line is an optional list bullet, then a label
and a colon written `Label:`, `**Label:**` or `**Label**:`, then its value.
The label is compared casefolded with runs of whitespace collapsed, against
the closed list `DESIGN_PARTS`: `invariant`, `observable inputs`, `grammar`,
`fail-closed default`. No other spelling counts. A part is one logical line;
its value is the rest of that line and must hold something other than
whitespace and the markdown markers `*`, `_` and backtick.

End. The block ends at the first logical line that is not a part line (a
blank line, a line with no label, or a line with any other label that is not
an unknown part, below), at the end of the place it sits in (below), or at
the end of the text. A part line after that point is outside the block and
does not count.

Unknown part. Until all four parts are named, a list-bullet label line
inside the block (one bullet, `-`, `*` or `+` and whitespace, then a label
and a colon in one of the three forms above) whose label is not in
`DESIGN_PARTS` does not end the block: it refuses as
`design_block_unknown_part: <label>`, the label compared and printed
casefolded with runs of whitespace collapsed. `- Precedence: ...` between
the Grammar and the Fail-closed default parts refuses
`design_block_unknown_part: precedence`. An opener is never such a line (it
starts the next block). A blank line, a line with no label and a label line
with no bullet still end the block wherever they sit, and once all four
parts are named a list-bullet line with any other label ends it too.
`design_tier.py` (the gate and `adopt`) reads the row-lines file
the same way, on every row, before it computes the scope digest, so the
digest an owner names never covers half a block.

Where the block sits.
  - Row lines: anywhere in the file. A row-lines file is the row's
    constraints text and carries no `TAG:` suffix, so the whole file is
    inside; a `TAG:` written there is ordinary text and bounds nothing.
  - A table row: only its last cell (`Constraints / gate`), and only before
    that cell's `TAG:` suffix. The suffix starts at the first `TAG:` in the
    cell that begins the cell or follows whitespace or `>` (the end of a
    `<br>`); from there to the end of the cell is outside, so part lines
    written after it do not belong to the block. A cell with no such `TAG:`
    is inside throughout.
  - Contract text, every other cell, and cell text from `TAG:` on are
    outside.

One block. Each opener inside starts a block: its opener line and its part
lines. Blocks whose lines are equal after whitespace normalisation (each
logical line stripped and every run of whitespace in it collapsed to one
space) are the same block, so a row-lines file and a SoT cell that carry the
same block pass as one. Blocks that differ are ambiguous.

Fail-closed default. A trigger row refuses, checked in this order, with
  - `design_path_unparsed: <row> (token '<piece>': <cause>)` when a piece of
    any source is outside the path grammar (below), whether or not the row
    carries a block: the lint cannot tell which file it names;
  - `design_block_misplaced: <row> (<where> ...)` when an opener or a
    misplaced opener sits outside, or a misplaced opener sits inside; the
    reason says where the block must go;
  - `design_block_missing: <row>` when no opener sits inside;
  - `design_block_unknown_part: <label> (<reason>)` when an inside block
    holds an unknown part (above); the first in text order is named;
  - `design_block_incomplete: <part>` when the block lacks a part, gives a
    part an empty value, or names a part twice, and when the row holds two
    different blocks (named `invariant`, the first part, since no block can
    be chosen). Parts are checked in `DESIGN_PARTS` order and the first
    problem is named; a parenthesised reason follows the name.

Trigger files
-------------

The trigger set is `GUARD_PATTERNS` (read from `scripts/review_receipts.py`,
never copied) plus `PARSER_PATTERNS`, `CHECKER_PATTERNS` and
`LAUNCH_PATTERNS`. Every path any source names counts, the `TAG:` reason and
contract text included, since a row has no fixed collision-group field and a
narrower read could miss a file.

Registered names
----------------

This module holds the loop's own parser names (`CODE_PARSER_PATTERNS`) and
names no file another layer owns. A layer registers its own parser and
launcher names as one JSON file in the registration folder
`design-triggers.d` beside this file, found from this file's own resolved
path. The folder is read once, at import:

  - `PARSER_PATTERNS` is every registered `parser` name, then
    `CODE_PARSER_PATTERNS`. Registered names come first, so a bare file name
    that matches both an exact registered name and a code-held glob
    (`skills/_lib/packet_writer*`) reports the exact name, as the matcher
    takes the first pattern whose last segment matches.
  - `LAUNCH_PATTERNS` is every registered `launch` name; no launcher name is
    held in code.

Grammar. The folder holds only regular files whose names end in `.json`; an
entry whose name starts with `.` is skipped. Files are read in name order
(sorted by code point). Each is a JSON object with exactly the keys
`version` (the integer 1), `parser` and `launch`; each of the last two is a
non-empty list of strings that are neither empty nor only whitespace. No name
repeats, compared casefolded: not within a file (in either list), not across
files, and not against `CODE_PARSER_PATTERNS`. A registration folder that
does not exist holds no registration.

Presence. The signal is the seats skill FOLDER, `skills/launch-seat` beside
this skill (`parents[1]` of this file), not the seats layer's files. When
anything exists at that path and the registration folder holds no
registration, the import refuses `design_triggers_unregistered`: a tree that
carries the seats skill carries its registration, so its parser and launcher
names are never silently dropped from the trigger set. When nothing exists
there and there is no registration, the module loads with
`CODE_PARSER_PATTERNS` only and an empty `LAUNCH_PATTERNS`. A loop-only tree
that still has the seats skill folder therefore refuses.

Fail-closed default. Every other folder refuses at import with
`DesignBlockError`, its text starting with the name, then the path:

  - `design_triggers_unreadable`: the folder path is not a directory (a
    symlink included), the folder cannot be listed, or a file cannot be
    read;
  - `design_triggers_entry_invalid`: an entry other than a regular file
    named `*.json` (a directory, a symlink, any other name);
  - `design_triggers_not_utf8`: a file's bytes are not UTF-8;
  - `design_triggers_not_json`: a file's text is not JSON;
  - `design_triggers_type_invalid`: not an object with exactly the three
    keys, a key named twice, or a `parser` or `launch` value that is not a
    list;
  - `design_triggers_version_invalid`: `version` is not the integer 1;
  - `design_triggers_empty`: a `parser` or `launch` list is empty;
  - `design_triggers_pattern_type_invalid`: a name is not a string;
  - `design_triggers_pattern_empty`: a name is empty or only whitespace;
  - `design_triggers_duplicate`: a name repeats (above);
  - `design_triggers_unregistered`: the seats skill folder exists and no
    file registers (Presence).

No refusal falls back to a shorter trigger set.

Lint and certification code (`CHECKER_PATTERNS`) is a rule, not a list: a
Python or shell module (a name ending in `.py` or `.sh`) under `skills/` or
`scripts/`, not under a `tests/` directory, whose file name contains `lint`,
`_check`, `check_`, `-check` or `verify` (`CHECKER_NAME_MARKS`), plus the
entry points `CHECKER_ENTRY_POINTS` names. The rule is written as the
patterns `CHECKER_RULE_PATTERNS` (`skills/**/*lint*.py` and so on), whose
`**` never takes a `tests` segment.

Path tokens. Each source's text is read by `row_paths.py`, which states
the lexer, the path grammar, the suspect rule and the matcher. Every piece
of text that holds a `/`, a `\\`, `&#`, a slash lookalike or a trigger file
name must parse as a path token: an optional `NAME=`, an optional `/` or
a home-relative root (or a leading `$VAR` segment), segments of `[A-Za-z0-9._*-]` and
`<name>` placeholders (never empty, `.` or `..`), an optional trailing `/`
and at most one `:N`, `:N-M`, `::name` or `#N` suffix. Otherwise it refuses
as `design_path_unparsed` with the first cause in this order: an empty path
or segment, a `.` or `..` segment, a character outside the name set, a
suffix, or a URL whose path names a trigger file. Only a parsed token is
matched against the trigger set: under any leading directories, by its
trailing segments when it is shorter than the pattern, with a placeholder
or `$VAR` read as `*`, and a bare file name against each pattern's last
segment. The checker rule's own `**` never takes a `tests` segment.

If `scripts/review_receipts.py` or `row_paths.py` cannot be loaded, or
`GUARD_PATTERNS` is not a non-empty tuple of strings, `DesignBlockError` is
raised and the caller refuses. A registration-folder refusal (Registered
names, above) is raised the same way, at import, so a caller that loads this
module refuses before any row is read.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

# The closed list of part labels, in the order they are checked.
DESIGN_PARTS = ("invariant", "observable inputs", "grammar", "fail-closed default")

# The loop's own parser names: files whose code parses text a lane, seat or
# reviewer wrote. Matched like GUARD_PATTERNS (segment by segment, casefolded,
# `**` = zero or more segments). Other layers register theirs in the
# registration folder; PARSER_PATTERNS, below, puts those first.
CODE_PARSER_PATTERNS = (
    "scripts/review_receipts.py",
    "scripts/review",
    "skills/_lib/packet_writer*",
    "skills/orchestrate/review_split.py",
    "skills/orchestrate/review_summary.py",
    "skills/_lib/sot_rows.py",
    "skills/_lib/contract_grammar.py",
)

# Lint and certification code: the checks that refuse a row (at chart, at
# brief render, at close) or a builder's return. The class is a rule: a
# Python or shell module (CHECKER_SUFFIXES) under skills/ or scripts/
# (CHECKER_ROOTS), not under a tests/ directory (CHECKER_EXCLUDED_DIR), whose
# file name contains one of CHECKER_NAME_MARKS. CHECKER_ENTRY_POINTS names the
# enforcement points by path: the ones the name marks miss, and the ones they
# cover, so the reported pattern is the file itself. Paths GUARD_PATTERNS
# already holds are not repeated here.
CHECKER_ROOTS = ("skills", "scripts")
CHECKER_SUFFIXES = (".py", ".sh")
CHECKER_NAME_MARKS = ("lint", "_check", "check_", "-check", "verify")
CHECKER_EXCLUDED_DIR = "tests"
CHECKER_ENTRY_POINTS = (
    "skills/orchestrate/ci_invocation_check.py",
    "scripts/lib/claimed-commit-check.sh",
    "scripts/verify",
    "skills/session-handoff/readiness_gate.py",
    "skills/session-handoff/row_state_lint.py",
    "skills/session-handoff/draft_review_gate.py",
    "skills/session-handoff/pr_head_sha_check.py",
    "skills/session-handoff/initiative_gate_rail.py",
)
# The rule as patterns. Their `**` never takes a CHECKER_EXCLUDED_DIR segment.
CHECKER_RULE_PATTERNS = tuple(
    f"{root}/**/*{mark}*{suffix}"
    for root in CHECKER_ROOTS
    for mark in CHECKER_NAME_MARKS
    for suffix in CHECKER_SUFFIXES
)
CHECKER_PATTERNS = CHECKER_ENTRY_POINTS + CHECKER_RULE_PATTERNS

# The registration folder, and the seats skill folder whose presence requires
# a registration (the module docstring, Registered names).
DESIGN_TRIGGERS_DIR = Path(__file__).resolve().parent / "design-triggers.d"
SEATS_SKILL_DIR = Path(__file__).resolve().parents[1] / "launch-seat"
DESIGN_TRIGGER_KEYS = ("parser", "launch")

REPO_ROOT = Path(__file__).resolve().parents[2]
REVIEW_RECEIPTS_PATH = REPO_ROOT / "scripts" / "review_receipts.py"
ROW_PATHS_PATH = Path(__file__).resolve().parent / "row_paths.py"

_BULLET = r"(?:[-*+]\s+)?"
_OPENER_FORMS = r"(?:\*\*DESIGN:\*\*|\*\*DESIGN\*\*:|DESIGN:)"
_OPENER_RE = re.compile(r"^" + _BULLET + _OPENER_FORMS + r"$")
_MISPLACED_OPENER_RE = re.compile(r"^.*\S\s*(?<![A-Za-z0-9_])" + _OPENER_FORMS + r"$")
_LABEL_FORMS = r"(?:\*\*(?P<a>[^*:]+):\*\*|\*\*(?P<b>[^*:]+)\*\*:|(?P<c>[^*:`]+):)(?P<value>.*)$"
_PART_RE = re.compile(r"^" + _BULLET + _LABEL_FORMS)
# A label line that starts with a list bullet: the only shape an unknown part takes.
_BULLET_LABEL_RE = re.compile(r"^[-*+]\s+" + _LABEL_FORMS)
_EMPTY_VALUE_CHARS = " \t*_`"
_TAG_BOUNDARY_RE = re.compile(r"(?:^|(?<=\s)|(?<=>))TAG:")

_WHERE_TO_GO = "it goes in the row's Constraints / gate cell before TAG:, or in the row-lines file"


class DesignBlockError(RuntimeError):
    """The trigger set could not be loaded."""


def _refuse(name: str, path: Path, detail: str) -> DesignBlockError:
    return DesignBlockError(f"{name}: {path}: {detail}")


def _registration_files(folder: Path) -> list[Path]:
    """The folder's registration files in name order; [] when it does not exist."""
    try:
        mode = folder.lstat().st_mode
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise _refuse("design_triggers_unreadable", folder, str(exc)) from exc
    if not stat.S_ISDIR(mode):
        raise _refuse("design_triggers_unreadable", folder, "not a directory")
    try:
        with os.scandir(folder) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError as exc:
        raise _refuse("design_triggers_unreadable", folder, str(exc)) from exc
    files: list[Path] = []
    for name in names:
        if name.startswith("."):
            continue
        path = folder / name
        try:
            entry_mode = path.lstat().st_mode
        except OSError as exc:
            raise _refuse("design_triggers_unreadable", path, str(exc)) from exc
        if not name.endswith(".json") or not stat.S_ISREG(entry_mode):
            raise _refuse(
                "design_triggers_entry_invalid",
                path,
                "the folder holds only regular files named *.json",
            )
        files.append(path)
    return files


def _read_registration(path: Path, seen: dict[str, str]) -> dict[str, tuple[str, ...]]:
    """One registration file's `parser` and `launch` lists; `seen` maps each
    casefolded name already taken to where it was taken."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise _refuse("design_triggers_unreadable", path, str(exc)) from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _refuse("design_triggers_not_utf8", path, str(exc)) from exc
    duplicate_keys: list[str] = []

    def keep_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        keys = [key for key, _ in pairs]
        duplicate_keys.extend(key for index, key in enumerate(keys) if key in keys[:index])
        return dict(pairs)

    try:
        document = json.loads(text, object_pairs_hook=keep_pairs)
    except ValueError as exc:
        raise _refuse("design_triggers_not_json", path, str(exc)) from exc
    if duplicate_keys:
        raise _refuse("design_triggers_type_invalid", path, f"duplicate key {duplicate_keys[0]!r}")
    if not isinstance(document, dict) or set(document) != {"version", *DESIGN_TRIGGER_KEYS}:
        raise _refuse("design_triggers_type_invalid", path, "expected exactly version, parser and launch")
    version = document["version"]
    if type(version) is not int or version != 1:
        raise _refuse("design_triggers_version_invalid", path, "expected the integer version 1")
    found: dict[str, tuple[str, ...]] = {}
    for key in DESIGN_TRIGGER_KEYS:
        names = document[key]
        if not isinstance(names, list):
            raise _refuse("design_triggers_type_invalid", path, f"{key} is not a list")
        if not names:
            raise _refuse("design_triggers_empty", path, f"{key} must not be empty")
        for index, name in enumerate(names):
            if not isinstance(name, str):
                raise _refuse("design_triggers_pattern_type_invalid", path, f"{key} {index} is not a string")
            if not name.strip():
                raise _refuse("design_triggers_pattern_empty", path, f"{key} {index} is empty or whitespace")
            folded = name.casefold()
            if folded in seen:
                raise _refuse(
                    "design_triggers_duplicate", path, f"{key} {index} {name!r} repeats {seen[folded]}"
                )
            seen[folded] = f"{path.name} {key} {index}"
        found[key] = tuple(names)
    return found


def _seats_skill_present() -> bool:
    """Whether anything exists at SEATS_SKILL_DIR; a path that cannot be
    checked counts as present (the refusal side)."""
    try:
        SEATS_SKILL_DIR.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return True


def _load_registrations() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(registered parser names, registered launch names), every file in
    name order, or a named DesignBlockError (the module docstring, Registered
    names)."""
    seen = {name.casefold(): f"code-held parser name {name!r}" for name in CODE_PARSER_PATTERNS}
    parser: list[str] = []
    launch: list[str] = []
    files = _registration_files(DESIGN_TRIGGERS_DIR)
    for path in files:
        registration = _read_registration(path, seen)
        parser.extend(registration["parser"])
        launch.extend(registration["launch"])
    if not files and _seats_skill_present():
        raise _refuse(
            "design_triggers_unregistered",
            DESIGN_TRIGGERS_DIR,
            f"the seats skill folder {SEATS_SKILL_DIR} exists, so its parser and launcher"
            " names must be registered here",
        )
    return tuple(parser), tuple(launch)


REGISTERED_PARSER_PATTERNS, REGISTERED_LAUNCH_PATTERNS = _load_registrations()

# Registered names first, then the loop's own (the module docstring explains
# the order). Both are complete tuples.
PARSER_PATTERNS: tuple[str, ...] = REGISTERED_PARSER_PATTERNS + CODE_PARSER_PATTERNS
LAUNCH_PATTERNS: tuple[str, ...] = REGISTERED_LAUNCH_PATTERNS


@lru_cache(maxsize=1)
def _review_receipts() -> Any:
    try:
        spec = importlib.util.spec_from_file_location(
            "design_block_review_receipts", REVIEW_RECEIPTS_PATH
        )
        if spec is None or spec.loader is None:
            raise DesignBlockError(f"cannot load {REVIEW_RECEIPTS_PATH}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except DesignBlockError:
        raise
    except Exception as exc:  # any load failure refuses
        raise DesignBlockError(f"cannot load {REVIEW_RECEIPTS_PATH}: {exc}") from exc
    patterns = getattr(module, "GUARD_PATTERNS", None)
    if (
        not isinstance(patterns, tuple)
        or not patterns
        or not all(isinstance(item, str) and item for item in patterns)
    ):
        raise DesignBlockError(f"GUARD_PATTERNS unreadable in {REVIEW_RECEIPTS_PATH}")
    if not callable(getattr(module, "pattern_match", None)):
        raise DesignBlockError(f"pattern_match unreadable in {REVIEW_RECEIPTS_PATH}")
    return module


def trigger_patterns() -> tuple[str, ...]:
    """GUARD_PATTERNS, then PARSER_PATTERNS, CHECKER_PATTERNS, LAUNCH_PATTERNS."""
    return (
        tuple(_review_receipts().GUARD_PATTERNS)
        + PARSER_PATTERNS
        + CHECKER_PATTERNS
        + LAUNCH_PATTERNS
    )


@lru_cache(maxsize=1)
def _row_paths() -> Any:
    """row_paths.py, the path grammar and matcher, loaded beside this file."""
    name = "design_block_row_paths"
    try:
        spec = importlib.util.spec_from_file_location(name, ROW_PATHS_PATH)
        if spec is None or spec.loader is None:
            raise DesignBlockError(f"cannot load {ROW_PATHS_PATH}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # dataclasses look the module up while building
        spec.loader.exec_module(module)
    except DesignBlockError:
        raise
    except Exception as exc:  # any load failure refuses
        sys.modules.pop(name, None)
        raise DesignBlockError(f"cannot load {ROW_PATHS_PATH}: {exc}") from exc
    return module


def _excluded_for(pattern: str) -> frozenset[str]:
    """The segments a pattern's own `**` never takes: `tests` for the checker rule."""
    if pattern in CHECKER_RULE_PATTERNS:
        return frozenset({CHECKER_EXCLUDED_DIR})
    return frozenset()


def logical_lines(text: str) -> list[str]:
    return _row_paths().logical_lines(text)


def trigger_matches(text: str) -> list[tuple[str, str]]:
    """Every (piece, pattern) pair where a parsed path token names a trigger file."""
    return _row_paths().scan(text, trigger_patterns(), _excluded_for).triggers


def unparsed(text: str) -> list[tuple[str, str]]:
    """Every (piece, cause) the path grammar refuses, in text order."""
    refusals = _row_paths().scan(text, trigger_patterns(), _excluded_for).refusals
    return [(refusal.piece, refusal.reason) for refusal in refusals]


def token_triggers(token: str, patterns: tuple[str, ...]) -> str | None:
    """The trigger pattern one piece names, or None (also when it does not parse)."""
    found = _row_paths().scan(token, patterns, _excluded_for).triggers
    return found[0][1] if found else None


def _label(match: re.Match[str]) -> str:
    """A label line's label, casefolded with runs of whitespace collapsed."""
    label = match.group("a") or match.group("b") or match.group("c") or ""
    return " ".join(label.split()).casefold()


def _part_line(line: str) -> tuple[str, str] | None:
    match = _PART_RE.match(line)
    if match is None:
        return None
    label = _label(match)
    if label not in DESIGN_PARTS:
        return None
    return label, match.group("value")


def _unknown_label(line: str) -> str | None:
    """The label of a list-bullet label line that names no part, or None.
    An opener is never one: it starts the next block."""
    if _is_opener(line):
        return None
    match = _BULLET_LABEL_RE.match(line)
    if match is None:
        return None
    label = _label(match)
    if not label or label in DESIGN_PARTS:
        return None
    return label


def _places(
    text: str, table_rows: Sequence[Sequence[str]], contract_text: str
) -> tuple[list[list[str]], list[tuple[str, list[str]]]]:
    """(inside places, (where, lines) outside places), as logical lines."""
    inside: list[list[str]] = []
    outside: list[tuple[str, list[str]]] = []
    if text:
        inside.append(logical_lines(text))
    for cells in table_rows:
        if not cells:
            continue
        for cell in cells[:-1]:
            outside.append(
                ("in a table cell other than the last (Constraints / gate)", logical_lines(cell))
            )
        last = cells[-1]
        boundary = _TAG_BOUNDARY_RE.search(last)
        if boundary is None:
            inside.append(logical_lines(last))
        else:
            inside.append(logical_lines(last[: boundary.start()]))
            outside.append(("after the cell's TAG: suffix", logical_lines(last[boundary.start() :])))
    if contract_text:
        outside.append(("in the contract: v3 block", logical_lines(contract_text)))
    return inside, outside


def _is_opener(line: str) -> bool:
    return _OPENER_RE.match(line) is not None


def _is_misplaced_opener(line: str) -> bool:
    return not _is_opener(line) and _MISPLACED_OPENER_RE.match(line) is not None


def _placement_refusal(
    row: str, inside: list[list[str]], outside: list[tuple[str, list[str]]]
) -> str | None:
    for where, lines in outside:
        if any(_is_opener(line) or _is_misplaced_opener(line) for line in lines):
            return f"design_block_misplaced: {row} (DESIGN: block {where}; {_WHERE_TO_GO})"
    for lines in inside:
        if any(_is_misplaced_opener(line) for line in lines):
            return (
                f"design_block_misplaced: {row} (DESIGN: must start its own line;"
                " in a cell, put <br> before it)"
            )
    return None


def _block_at(lines: Sequence[str], index: int) -> tuple[list[str], str | None]:
    """The block whose opener is `lines[index]`: its opener and part lines,
    and the unknown part that stopped it before all four parts were named
    (None when a blank, unlabelled or other line ended it, or the text did)."""
    block = [lines[index]]
    named: set[str] = set()
    for following in lines[index + 1 :]:
        part = _part_line(following)
        if part is not None:
            block.append(following)
            named.add(part[0])
            continue
        if len(named) < len(DESIGN_PARTS):
            return block, _unknown_label(following)
        break
    return block, None


def _blocks(inside: list[list[str]]) -> list[tuple[str, ...]]:
    """Each inside block as its normalised lines, duplicates dropped, in order."""
    blocks: list[tuple[str, ...]] = []
    for lines in inside:
        for index, line in enumerate(lines):
            if not _is_opener(line):
                continue
            block = _block_at(lines, index)[0]
            blocks.append(tuple(" ".join(item.split()) for item in block))
    return list(dict.fromkeys(blocks))


def _unknown_part(inside: list[list[str]]) -> str | None:
    """The first unknown part of any inside block, in text order, or None."""
    for lines in inside:
        for index, line in enumerate(lines):
            if not _is_opener(line):
                continue
            unknown = _block_at(lines, index)[1]
            if unknown is not None:
                return unknown
    return None


def _unknown_part_reason(label: str) -> str:
    return (
        f"design_block_unknown_part: {label} (a list-bullet label inside a DESIGN: block before "
        f"its four parts are named; the block holds only {', '.join(DESIGN_PARTS)}, so end it "
        "with a blank line before any other label)"
    )


def unknown_part_refusal(text: str = "", *, table_rows: Sequence[Sequence[str]] = ()) -> str | None:
    """`design_block_unknown_part` for the first unknown part of a block the
    row's inside places hold (its row lines, and each table row's last cell
    before `TAG:`), or None.

    Unlike `design_refusal` it reads every row, whether or not it names a
    trigger file: `design_tier.py` calls it before it computes the scope
    digest. Raises DesignBlockError when row_paths.py cannot be loaded.
    """
    inside, _outside = _places(text, table_rows, "")
    label = _unknown_part(inside)
    return None if label is None else _unknown_part_reason(label)


def _block_refusal(block: tuple[str, ...]) -> str | None:
    values: dict[str, str] = {}
    for line in block[1:]:
        part = _part_line(line)
        if part is None:  # _blocks keeps part lines only; stop rather than guess
            break
        label, value = part
        if label in values:
            return f"design_block_incomplete: {label} (named twice)"
        values[label] = value
    for label in DESIGN_PARTS:
        if label not in values:
            return f"design_block_incomplete: {label} (absent)"
        if not values[label].strip(_EMPTY_VALUE_CHARS):
            return f"design_block_incomplete: {label} (empty value)"
    return None


def design_refusal(
    row: str,
    text: str = "",
    *,
    table_rows: Sequence[Sequence[str]] = (),
    contract_text: str = "",
) -> str | None:
    """The refusal for a row, or None when it passes.

    `text` is row lines; `table_rows` the row's SoT table lines as cells;
    `contract_text` its `contract: v3` block. A row that names no trigger
    file passes unchecked. Raises DesignBlockError when the trigger set
    cannot be loaded.
    """
    patterns = trigger_patterns()
    row_paths = _row_paths()
    sources = [text, *(cell for cells in table_rows for cell in cells), contract_text]
    found: list[tuple[str, str]] = []
    for source in sources:
        if not source:
            continue
        result = row_paths.scan(source, patterns, _excluded_for)
        if result.refusals:
            first = result.refusals[0]
            return f"design_path_unparsed: {row} (token '{first.piece}': {first.reason})"
        found.extend(result.triggers)
    if not found:
        return None
    inside, outside = _places(text, table_rows, contract_text)
    refusal = _placement_refusal(row, inside, outside)
    if refusal is not None:
        return refusal
    blocks = _blocks(inside)
    if not blocks:
        return f"design_block_missing: {row}"
    unknown = _unknown_part(inside)
    if unknown is not None:
        return _unknown_part_reason(unknown)
    if len(blocks) > 1:
        return f"design_block_incomplete: {DESIGN_PARTS[0]} (more than one DESIGN: block)"
    return _block_refusal(blocks[0])
