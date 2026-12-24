"""Shared grammar for the markdown wave source of truth.

This module recognizes syntax only. Callers retain policy: queue boundary choice,
required table width, duplicate handling, whether a row/table is required, and
all validation after parsing.
"""
from __future__ import annotations

import argparse
import importlib.util
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
import re
import sys
from typing import Iterable, Iterator, Literal, Sequence


def _load_contract_grammar():
    """Load the contract-v3 grammar once, by path, under its module name.

    Callers load this module both by import and by file location. Reusing
    ``sys.modules['contract_grammar']`` keeps the re-exported objects identical
    to a direct import of that module.
    """
    name = "contract_grammar"
    loaded = sys.modules.get(name)
    if loaded is not None:
        return loaded
    path = Path(__file__).resolve().parent / "contract_grammar.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_contract_grammar = _load_contract_grammar()
ROW_ID_PATTERN = _contract_grammar.ROW_ID_PATTERN
CONTRACT_MARKER = _contract_grammar.CONTRACT_MARKER
CONTRACT_FIELDS = _contract_grammar.CONTRACT_FIELDS
_ROW_ID_RE = _contract_grammar._ROW_ID_RE
_ROW_HEADING_RE = _contract_grammar._ROW_HEADING_RE
ContractShapeError = _contract_grammar.ContractShapeError
is_row_id = _contract_grammar.is_row_id
row_heading_id = _contract_grammar.row_heading_id
contract_heading_id = _contract_grammar.contract_heading_id
parse_contract_fields = _contract_grammar.parse_contract_fields
_LENIENT_KEY_RE = _contract_grammar._LENIENT_KEY_RE
ORIGIN_PAIR = _contract_grammar.ORIGIN_PAIR
contract_key_lines = _contract_grammar.contract_key_lines

QUEUE_TABLE_HEADER = "| # | Item | Who | Size | Source | Constraints / gate |"
QUEUE_TABLE_SEPARATOR = "|---|------|-----|------|--------|--------------------|"

_QUEUE_HEADING_RE = re.compile(r"^## Queue ([A-Z]+)\b")
_QUEUE_HEADER_RE = re.compile(
    r"^\|\s*#\s*\|\s*Item\s*\|\s*Who\s*\|\s*Size\s*\|\s*Source\s*\|"
    r"\s*Constraints\s*/\s*gate\s*\|\s*$",
    re.IGNORECASE,
)
_TABLE_SEPARATOR_RE = re.compile(r"^\|(?:\s*:?-+:?\s*\|){6}\s*$")
_SESSION_HEADER_RE = re.compile(
    r"^(?P<marks>#{1,6})\s*Session #(?P<number>\d+)\b(?P<tail>[^\n]*)",
    re.MULTILINE,
)
_ROLL_HEADING_RE = re.compile(
    r"^###\s+ROLL\s+(?P<queue>[A-Z]+)-(?P<number>\d+)\b(?P<tail>[^\n]*)$"
)
_SESSION_DATE_RE = re.compile(r"\((\d{4}-\d{2}-\d{2})")


@dataclass(frozen=True)
class SessionHeader:
    start: int
    end: int
    level: int
    number: int
    tail: str


@dataclass(frozen=True)
class RollStamp:
    start: int
    end: int
    line_start: int
    line_end: int
    queue: str
    number: int
    tail: str


def queue_heading_id(line: str) -> str | None:
    """Return the letters from a level-two ``Queue`` heading."""
    match = _QUEUE_HEADING_RE.match(line)
    return match.group(1) if match else None


def queue_span(
    lines: Sequence[str],
    queue: str | None = None,
    *,
    boundary: Literal["queue", "h2"] = "queue",
) -> tuple[int, int] | None:
    """Return one Queue section's ``[start, end)`` span, or ``None``.

    ``queue`` selects that letter's last occurrence; otherwise the last Queue is
    selected. ``boundary`` is caller policy: the next Queue heading, or the next
    level-two heading of any kind.
    """
    headings = [
        (index, name)
        for index, line in enumerate(lines)
        if (name := queue_heading_id(line)) is not None
    ]
    if not headings:
        return (0, len(lines)) if queue is None else None
    starts = [index for index, name in headings if queue is None or name == queue]
    if not starts:
        return None
    start = starts[-1]
    if boundary == "queue":
        is_boundary = lambda line: queue_heading_id(line) is not None
    elif boundary == "h2":
        is_boundary = lambda line: line.startswith("## ")
    else:
        raise ValueError(f"unknown queue boundary policy: {boundary!r}")
    end = next(
        (index for index in range(start + 1, len(lines)) if is_boundary(lines[index])),
        len(lines),
    )
    return start, end


def split_table_row(line: str, *, trim_outer: bool = False) -> list[str]:
    r"""Split on unescaped pipes using CommonMark backslash parity.

    A pipe is escaped iff its immediately preceding backslash run has ODD
    length. An EVEN run is escaped backslashes followed by a real delimiter.
    This single-pass rule is the PR #241 round-3 fix: the earlier
    ``(?<!\\)\|`` lookbehind inspected only the last character and therefore
    merged a doubled-backslash delimiter into the preceding cell. Cells get
    the existing cosmetic ``\|`` unescape after boundaries are decided.

    ``trim_outer`` removes the empty cells made by physical leading and
    trailing delimiters. Width requirements are policy and stay with callers:
    readiness requires exactly eight raw cells, while loose consumers require
    six content cells.
    """
    text = line.strip()
    cells: list[str] = []
    current: list[str] = []
    backslash_run = 0
    for char in text:
        if char == "|":
            if backslash_run % 2:
                current.append(char)
            else:
                cells.append("".join(current))
                current = []
            backslash_run = 0
            continue
        current.append(char)
        backslash_run = backslash_run + 1 if char == "\\" else 0
    cells.append("".join(current))
    parsed = [cell.strip().replace("\\|", "|") for cell in cells]
    if trim_outer:
        if text.startswith("|") and parsed and parsed[0] == "":
            parsed = parsed[1:]
        if text.endswith("|") and parsed and parsed[-1] == "":
            parsed = parsed[:-1]
    return parsed


def iter_queue_table_bodies(sot_text: str) -> Iterator[list[str]]:
    """Yield bodies of real six-column Queue-shaped markdown tables.

    A matching header immediately followed by a six-column separator opens a
    body; consecutive pipe-prefixed lines belong to it. Binding lookup to these
    bodies closes PR #241's decoy-row attack, where an unrelated pipe-prefixed
    line elsewhere in the SoT could hijack a readiness verdict.
    """
    lines = sot_text.splitlines()
    index = 0
    while index < len(lines):
        if (
            _QUEUE_HEADER_RE.match(lines[index].strip())
            and index + 1 < len(lines)
            and _TABLE_SEPARATOR_RE.match(lines[index + 1].strip())
        ):
            body: list[str] = []
            cursor = index + 2
            while cursor < len(lines) and lines[cursor].lstrip().startswith("|"):
                body.append(lines[cursor])
                cursor += 1
            yield body
            index = cursor
        else:
            index += 1


def iter_session_headers(
    text: str, *, levels: Iterable[int] | None = None
) -> Iterator[SessionHeader]:
    """Yield recognized ``Session #N`` headings, optionally filtered by level."""
    allowed = None if levels is None else frozenset(levels)
    for match in _SESSION_HEADER_RE.finditer(text):
        level = len(match.group("marks"))
        if allowed is not None and level not in allowed:
            continue
        yield SessionHeader(
            start=match.start(),
            end=match.end(),
            level=level,
            number=int(match.group("number")),
            tail=match.group("tail"),
        )


def iter_roll_stamps(text: str, *, queue: str | None = None) -> Iterator[RollStamp]:
    """Yield ``### ROLL <QUEUE>-<N>`` sections, optionally for one queue.

    A stamp ends at the next heading at level three or higher. Character and
    line offsets are half-open, matching ``queue_span`` and making the locator
    usable without reparsing or normalizing the selected bytes.
    """
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    for index, line in enumerate(lines):
        match = _ROLL_HEADING_RE.match(line.rstrip("\r\n"))
        if match is None or (queue is not None and match.group("queue") != queue):
            continue
        end = next(
            (
                cursor
                for cursor in range(index + 1, len(lines))
                if re.match(r"^#{1,3}(?:\s|$)", lines[cursor])
            ),
            len(lines),
        )
        yield RollStamp(
            start=offsets[index],
            end=offsets[end],
            line_start=index,
            line_end=end,
            queue=match.group("queue"),
            number=int(match.group("number")),
            tail=match.group("tail"),
        )


def iter_text_lines(path: str | Path, *, chunk_size: int = 1 << 16) -> Iterator[str]:
    """Yield a file's lines, endings kept, without holding the file.

    The lines are exactly ``Path.read_text(encoding="utf-8").splitlines(keepends=True)``:
    the same strict decoding and newline translation, and the same set of line
    terminators, so a caller's line numbers do not move when it switches to this
    reader. Only the unterminated tail of a chunk is carried to the next one.
    """
    carry = ""
    with open(path, encoding="utf-8") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            pieces = (carry + chunk).splitlines(keepends=True)
            carry = ""
            if pieces and pieces[-1].splitlines()[0] == pieces[-1]:
                carry = pieces.pop()
            yield from pieces
    if carry:
        yield carry


def read_queue_section(
    path: str | Path,
    queue: str | None = None,
    *,
    boundary: Literal["queue", "h2"] = "queue",
) -> tuple[int, str] | None:
    """Read one Queue section from a file, keeping only that section in memory.

    Returns ``(first_line_index, text)`` for the span ``queue_span`` would select
    over the whole file (``queue`` letter's last occurrence, or the last Queue;
    ``boundary`` is the same caller policy), or ``None`` when no such section
    exists. A file with no Queue heading at all is, as in ``queue_span``, one
    section when no letter is asked for. ``first_line_index`` is the section's
    zero-based line in the file, so a caller keeps absolute line numbers.
    """
    if boundary == "queue":
        is_boundary = lambda line: queue_heading_id(line) is not None
    elif boundary == "h2":
        is_boundary = lambda line: line.startswith("## ")
    else:
        raise ValueError(f"unknown queue boundary policy: {boundary!r}")
    # Lines before the first Queue heading matter only when the file has none.
    preamble: list[str] | None = [] if queue is None else None
    first = 0
    section: list[str] | None = None
    collecting = False
    for index, line in enumerate(iter_text_lines(path)):
        name = queue_heading_id(line)
        if name is not None:
            preamble = None
            if queue is None or name == queue:
                first, section, collecting = index, [line], True
                continue
        if collecting:
            if is_boundary(line):
                collecting = False
            else:
                section.append(line)
        elif section is None and preamble is not None:
            preamble.append(line)
    if section is not None:
        return first, "".join(section)
    if preamble is not None:
        return 0, "".join(preamble)
    return None


def session_heading_line(path: str | Path, session_n: int) -> int | None:
    """One-based line of the first ``## Session #N`` heading in a file, or ``None``."""
    pattern = re.compile(rf"^## Session #{session_n}(?:\s.*)?$")
    for number, line in enumerate(iter_text_lines(path), start=1):
        if pattern.match(line.splitlines()[0]):
            return number
    return None


def _heading_span(lines: Sequence[str], prefix: str) -> tuple[int, int] | None:
    marks = re.match(r"^(#{1,6})\s", prefix)
    if marks is None:
        raise ValueError("--heading must begin with a Markdown heading")
    level = len(marks.group(1))
    starts = [
        index
        for index, line in enumerate(lines)
        if line.rstrip("\r\n").startswith(prefix)
    ]
    if not starts:
        return None
    start = starts[-1]
    end = next(
        (
            index
            for index in range(start + 1, len(lines))
            if re.match(rf"^#{{1,{level}}}(?:\s|$)", lines[index])
        ),
        len(lines),
    )
    return start, end


def _session_spans(text: str, last: int | None) -> list[tuple[int, int, int, int]]:
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    starts = []
    for header in iter_session_headers(text, levels=(2,)):
        line_index = bisect_right(offsets, header.start) - 1
        starts.append(line_index)
    if last is not None:
        starts = starts[-last:]
    spans = []
    for start in starts:
        end = next(
            (
                index
                for index in range(start + 1, len(lines))
                if re.match(r"^#{1,2}(?:\s|$)", lines[index])
            ),
            len(lines),
        )
        spans.append((start, end, offsets[start], offsets[end]))
    return spans


def _write_sections(
    text: str,
    spans: Sequence[tuple[int, int, int, int]],
    label: str,
) -> None:
    total = len(text.encode("utf-8"))
    for line_start, line_end, char_start, char_end in spans:
        body = text[char_start:char_end]
        byte_count = len(body.encode("utf-8"))
        sys.stdout.write(
            f"# sot_rows section {label} lines={line_start + 1}-{line_end} "
            f"bytes={byte_count} of {total}\n"
        )
        sys.stdout.write(body)


def _section_command(args: argparse.Namespace) -> int:
    path = Path(args.sot)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))

    if args.queue is not None:
        span = queue_span(lines, args.queue, boundary="h2")
        label = f"queue={args.queue}"
        spans = [] if span is None else [
            (span[0], span[1], offsets[span[0]], offsets[span[1]])
        ]
    elif args.roll is not None:
        label = f"roll={args.roll}"
        spans = [
            (
                stamp.line_start,
                stamp.line_end,
                stamp.start,
                stamp.end,
            )
            for stamp in iter_roll_stamps(text, queue=args.roll)
        ]
    elif args.sessions:
        label = "sessions" + (f" last={args.last}" if args.last is not None else "")
        spans = _session_spans(text, args.last)
    else:
        span = _heading_span(lines, args.heading)
        label = f"heading={args.heading!r}"
        spans = [] if span is None else [
            (span[0], span[1], offsets[span[0]], offsets[span[1]])
        ]

    if not spans:
        print(f"sot_rows: no section matched {label}", file=sys.stderr)
        return 2
    _write_sections(text, spans, label)
    return 0


def _grep_command(args: argparse.Namespace) -> int:
    pattern = re.compile(args.pattern)
    text = Path(args.sot).read_text(encoding="utf-8")
    for number, line in enumerate(text.splitlines(), 1):
        if pattern.search(line):
            clipped = line[:160]
            print(f"{number}:{clipped}")
    return 0


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sot_rows.py",
        description="Page wave-SoT sections through the shared markdown grammar.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    section = commands.add_parser("section")
    section.add_argument("sot")
    selectors = section.add_mutually_exclusive_group(required=True)
    selectors.add_argument("--queue")
    selectors.add_argument("--roll")
    selectors.add_argument("--sessions", action="store_true")
    selectors.add_argument("--heading")
    section.add_argument("--last", type=int)
    section.set_defaults(run=_section_command)

    grep_parser = commands.add_parser("grep")
    grep_parser.add_argument("sot")
    grep_parser.add_argument("pattern")
    grep_parser.set_defaults(run=_grep_command)

    args = parser.parse_args(argv)
    if getattr(args, "last", None) is not None:
        if not args.sessions:
            parser.error("--last requires --sessions")
        if args.last < 1:
            parser.error("--last must be positive")
    return args.run(args)


def session_header_date(header: SessionHeader) -> str | None:
    """Return the first parenthesized ISO-shaped date in a session heading."""
    match = _SESSION_DATE_RE.search(header.tail)
    return match.group(1) if match else None


if __name__ == "__main__":
    raise SystemExit(_main())
