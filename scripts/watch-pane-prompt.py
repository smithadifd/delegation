#!/usr/bin/env python3
"""Capture a cmux terminal and surface interactive prompts to the operator."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import textwrap
import unicodedata
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path


def _load_cmux_calls() -> tuple[Callable[..., list[str]], ...]:
    """The named cmux calls from cmux_calls.py beside this file.

    Exits with a named refusal when the file cannot be loaded, or when one of
    its functions is missing, fails or returns no argument list, here or at any
    later call. No cmux argument list is written out in this file to fall back
    on.
    """
    path = Path(__file__).with_name("cmux_calls.py")

    def refuse(exc: Exception) -> None:
        print(
            f"watch_pane_prompt_refused_calls_file: {path} gave no usable call ({exc}); "
            "that cmux call was not made",
            file=sys.stderr,
        )
        raise SystemExit(5) from None

    def checked(name: str, *placeholders: object) -> Callable[..., list[str]]:
        function = getattr(calls, name)

        def build(cmux: str, *values: object) -> list[str]:
            try:
                call = function(cmux, *values)
                if not isinstance(call, list) or len(call) < 2 or call[0] != cmux:
                    raise ValueError(f"{name} returned no argument list")
            except Exception as exc:
                refuse(exc)
            return call

        # Tried once now, so a broken function is refused before any cmux call.
        build("cmux", *placeholders)
        return build

    try:
        spec = importlib.util.spec_from_file_location("cmux_calls", path)
        calls = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(calls)
        return (
            checked("cmux_call_read_screen", "--workspace", "workspace:0", 1),
            checked("cmux_call_surface_size", "--workspace", "workspace:0"),
            checked("cmux_call_workspace_list"),
        )
    except Exception as exc:
        refuse(exc)


cmux_call_read_screen, cmux_call_surface_size, cmux_call_workspace_list = _load_cmux_calls()

ANSI_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
AUTO_DENY_LINE = re.compile(
    r"^(?P<prefix>\s*(?:[│┃]\s*)?This request will automatically deny this request in )"
    r"(?P<countdown>\d+:\d{2})(?P<suffix>\s*(?:[│┃])?\s*)$",
    re.IGNORECASE,
)
# Claude Code may append hints to a dialog footer, each after a `·`, as it does
# with ` · ctrl+x ctrl+k twice to stop background agents` while a background
# agent runs. A footer must start with its known text; after that, only such
# hint segments may follow before the optional box edge.
FOOTER_HINTS = r"(?:\s*·\s*[^·│┃\s](?:[^·│┃]*[^·│┃\s])?)*"
SELECTION_FOOTER = re.compile(
    r"^\s*(?:[│┃]\s*)?(?:enter|space)\s+to\s+(?:select|submit)\s*·\s*"
    r"↑/↓\s+to\s+(?:navigate|move)(?:\s*·\s*Esc\s+to\s+cancel)?"
    + FOOTER_HINTS
    + r"\s*(?:[│┃])?\s*$",
    re.IGNORECASE,
)
SELECTION_OPTION = re.compile(
    r"^\s*(?:[│┃]\s*)?❯\s+(?:\d+[.)]\s+)?\S.*?(?:\s*[│┃])?\s*$"
)
QUESTION_LINE = re.compile(r"^\s*(?:[│┃]\s*)?Do you want to proceed\?\s*(?:[│┃])?\s*$", re.IGNORECASE)
PERMISSION_FOOTER = re.compile(
    r"^\s*(?:[│┃]\s*)?Esc\s+to\s+cancel\s*·\s*Tab\s+to\s+amend"
    + FOOTER_HINTS
    + r"\s*(?:[│┃])?\s*$",
    re.IGNORECASE,
)
TOP_BORDER = re.compile(r"^\s*╭.*╮\s*$")
# Claude Code's exit dialog while background work runs: the header, the tasks
# that stop on exit, then exactly these three numbered choices in this order,
# above the `Enter to confirm · Esc to cancel` footer. A capture that shows the
# header or the footer without all three choices is not this dialog.
EXIT_DIALOG_HEADER = re.compile(r"^\s*(?:[│┃]\s*)?Background work is running\s*(?:[│┃])?\s*$")
EXIT_DIALOG_OPTIONS = (
    "exit and stop tasks",
    "move to background and exit",
    "stay",
)
EXIT_DIALOG_HEADER_ROWS = 40
SEND_GUARD_MARKER = re.compile(
    r"requires confirmation|Do you want to proceed|"
    r"Do you want to (?:make this edit|create)|Esc to cancel",
    re.IGNORECASE,
)
TRUST_FOOTER = re.compile(
    r"^\s*(?:[│┃]\s*)?Enter\s+to\s+confirm\s*[·,]\s*Esc\s+to\s+cancel"
    + FOOTER_HINTS
    + r"\s*(?:[│┃])?\s*$",
    re.IGNORECASE,
)
DIALOG_OPTION = re.compile(
    r"^\s*(?:[│┃]\s*)?(?P<cursor>❯\s*)?(?P<number>[1-9]\d?)\.\s+(?P<text>\S.*?)(?:\s*[│┃])?\s*$"
)
OPTION_CONTINUATION = re.compile(r"^\s*(?:[│┃])?\s{4,}(?P<text>[^\s❯│┃].*?)(?:\s*[│┃])?\s*$")
# A trust option row without a number, as Claude Code 2.1.310 draws the dialog.
TRUST_OPTION_ROW = re.compile(r"^\s*(?:[│┃]\s*)?(?P<cursor>❯\s*)?(?P<text>\S.*?)(?:\s*[│┃])?\s*$")
QUESTION_START = re.compile(r"^\s*(?:[│┃]\s*)?Do you want to\b")
PERMISSION_QUESTION = re.compile(r"Do you want to \S.*\?")
FRAME_RULE = re.compile(r"^\s*─{20,}\s*$")
BOX_RULE = re.compile(r"[─━╌═╭╮╰╯]+")
BORDER_EDGES = re.compile(r"^\s*[│┃]?\s*|\s*[│┃]?\s*$")
# A watcher's pane target and state key: a workspace short ref, or the
# workspace UUID, which a launch whose pointer send failed arms its watcher by
# (launch-seat.sh), since no concurrent retire can reassign it.
WORKSPACE_UUID = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
)
PANE_KEY = rf"workspace:\d+|{WORKSPACE_UUID.pattern}"
# One complete pane-episodes.log line written by this watcher. Closed torn
# lines never match it. Besides a pane's workspace, the workspace field names
# the lineage scan (`lineage`) or the launcher's watch loop (`watcher`).
OWED_PANE_RECORD = re.compile(
    r"(?P<stamp>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)\t"
    r"(?P<event>pane_blocked|pane_unknown|pane_clear)\t"
    rf"(?P<workspace>{PANE_KEY}|lineage|watcher) (?P<reason>[a-z_]+) (?P<key>[0-9a-f]{{16}}|-)(?: [^\t]*)?"
)
# A capture error that names the cmux control socket being unreachable or
# unresponsive is a host outage, shared by every seat on the machine, not a
# fault of one seat. Matched against the lowercased error text; any other
# capture_failed cause (a missing workspace, an empty detail) stays per-seat.
HOST_OUTAGE_PATTERNS = (
    ("socket_refused", re.compile(r"connection refused|errno 61|failed to connect to socket")),
    ("socket_timeout", re.compile(r"did not respond within|command timed out")),
    (
        "socket_missing",
        re.compile(
            r"socket.{0,80}(?:no such file|not found|does not exist|missing)"
            r"|(?:no such file|not found|does not exist).{0,80}\.sock\b"
        ),
    ),
)
# One host outage is one ping across every watcher on the machine. The marker
# stays fresh while any watcher still sees the outage; one that was last seen
# longer ago than the window is a past outage and never covers a new one.
HOST_OUTAGE_WINDOW_SECONDS = 600
HOST_OUTAGE_SKEW_SECONDS = 60
HOST_STATE_DIR_ENV = "WATCH_PANE_HOST_STATE_DIR"
HOST_OUTAGE_MARKER = "cmux-outage.marker"
HOST_OUTAGE_LOCK = "cmux-outage.lock"
# pinged is 0 (owed), 1 (sent) or 2 (a watcher has claimed the send and is
# running the notifier); a claim also records when it began and which process.
HOST_OUTAGE_ROW = re.compile(
    r"v2\t(?P<first>\d+)\t(?P<last>\d+)\t(?P<polls>\d+)\t(?P<pinged>[012])"
    r"(?:\t(?P<claimed>\d+)\t(?P<claimant>\d+))?\n"
)
# An outage pings only once it has been seen on at least this many polls (from
# any watcher) spanning at least this many seconds from its first sighting.
HOST_OUTAGE_PING_MIN_POLLS = 2
HOST_OUTAGE_PING_MIN_SECONDS = 120
HOST_NOTIFY_TIMEOUT_SECONDS = 30
# Must exceed needs-andrew.sh's own deadline (NEEDS_ANDREW_DEADLINE_SECS=40), so a
# send that lands late is not reported failed and sent again.
UNKNOWN_NOTIFY_TIMEOUT_SECONDS = 45
# A claimed send younger than the notifier timeout plus this margin is covered
# (its claimant is still sending); an older claim means the claimant died.
HOST_CLAIM_MARGIN_SECONDS = 15
# Tests move the clock by naming the epoch second here; unset, the wall clock is used.
NOW_ENV = "WATCH_PANE_NOW"
# A seat's unreadable pane pings only once it has failed on at least this many
# consecutive polls spanning at least this many seconds. A pane that stays
# unreadable with a gap between polls longer than the gap is a new episode.
UNKNOWN_PING_MIN_POLLS = 2
UNKNOWN_PING_MIN_SECONDS = 120
UNKNOWN_EPISODE_GAP_SECONDS = 600
UNKNOWN_EPISODES_NAME = ".pane-unknown-episodes"
LINEAGE_KEY = "lineage"
WATCHER_KEY = "watcher"
# The holds the launcher decides itself, recorded under WATCHER_KEY; `clear` ends one.
HOLD_REASONS = ("helper_failed", "status_stale", "status_unreadable", "clear")
QUESTION_MAX_ROWS = 3
TRUST_OPTIONS = ("yes, i trust this folder", "no, exit")
# Pane episodes live in their own file, never in owed.log: owed-flush.sh counts
# every owed.log line as a denial and rotates the file away.
PANE_EPISODES_LOG_NAME = "pane-episodes.log"
OWED_FIELD_BYTES = 200
OWED_TORN_FIELD = b"torn_line"
OWED_TORN_MARK = b"\t" + OWED_TORN_FIELD + b"\n"
INPUT_LINE = re.compile(r"^\s*(?:[│┃]\s*)?(?:❯|>|›)\s?(?P<text>.*?)(?:\s*[│┃])?\s*$")
BUSY_STATUS = re.compile(r"\b(?:press\s+)?esc\s+to\s+interrupt\b", re.IGNORECASE)


def idle_top_level_input_status(text: str) -> tuple[bool, str | None]:
    """Require an empty top-level input and reject Claude's active-turn status."""
    if BUSY_STATUS.search(text) is not None:
        return False, "pane_target_busy"
    for line in reversed(text.splitlines()):
        match = INPUT_LINE.fullmatch(line)
        if match is not None:
            if not match.group("text").strip():
                return True, None
            return False, "pane_top_level_input_not_empty"
    return False, "pane_top_level_input_missing"



def clean_capture(text: str) -> str:
    text = ANSI_ESCAPE.sub("", text).replace("\r", "")
    lines = text.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def _strip_border(line: str) -> str:
    return BORDER_EDGES.sub("", line)


def _option_block(lines: list[str], footer_index: int) -> tuple[int, list[str]] | None:
    """The numbered option run above a dialog footer: (index of option 1, texts).

    Blank rows between the run and the footer are skipped. The run must be
    numbered 1..n with n >= 2 and carry exactly one cursor; a row indented four
    or more cells that is not itself an option continues the option above it.
    """
    index = footer_index - 1
    while index >= 0 and not _strip_border(lines[index]):
        index -= 1
    rows: list[tuple[int, re.Match[str] | None]] = []
    while index >= 0:
        option = DIALOG_OPTION.fullmatch(lines[index])
        if option is not None:
            rows.append((index, option))
        elif OPTION_CONTINUATION.fullmatch(lines[index]) is not None:
            rows.append((index, None))
        else:
            break
        index -= 1
    rows.reverse()
    while rows and rows[0][1] is None:
        rows.pop(0)
    if not rows:
        return None
    options: list[str] = []
    cursors = 0
    for row_index, option in rows:
        if option is None:
            options[-1] = f"{options[-1]} {_strip_border(lines[row_index])}"
            continue
        if int(option.group("number")) != len(options) + 1:
            return None
        cursors += option.group("cursor") is not None
        options.append(option.group("text"))
    if len(options) < 2 or cursors != 1:
        return None
    return rows[0][0], options


def _permission_dialog_at(lines: list[str], footer_index: int) -> tuple[str, None, str] | None:
    if PERMISSION_FOOTER.fullmatch(lines[footer_index]) is None:
        return None
    block = _option_block(lines, footer_index)
    if block is None:
        return None
    question_end = block[0] - 1
    if question_end < 0 or not _strip_border(lines[question_end]).endswith("?"):
        return None
    question_start = next(
        (
            index
            for index in range(question_end, max(-1, question_end - QUESTION_MAX_ROWS), -1)
            if QUESTION_START.match(lines[index])
        ),
        None,
    )
    if question_start is None:
        return None
    rows = [_strip_border(lines[index]) for index in range(question_start, question_end + 1)]
    if not all(rows) or PERMISSION_QUESTION.fullmatch(" ".join(rows)) is None:
        return None
    start = next(
        (
            index
            for index in range(question_start - 1, max(-1, question_start - 41), -1)
            if FRAME_RULE.fullmatch(lines[index])
        ),
        max(0, question_start - 5),
    )
    return "permission_dialog", None, "\n".join(lines[start : footer_index + 1])


def _unnumbered_trust_options(lines: list[str], footer_index: int) -> int | None:
    """The index of the first row of an unnumbered trust option pair above a footer.

    Blank rows above the footer are passed over. The rows from there up to the next
    blank row must be exactly the two trust options, in either order, with the
    cursor on one of them.
    """
    index = footer_index - 1
    while index >= 0 and not _strip_border(lines[index]):
        index -= 1
    rows = []
    while index >= 0 and _strip_border(lines[index]):
        rows.append(index)
        index -= 1
    if len(rows) != len(TRUST_OPTIONS):
        return None
    shown = set()
    cursors = 0
    for row in rows:
        option = TRUST_OPTION_ROW.fullmatch(lines[row])
        if option is None:
            return None
        cursors += option.group("cursor") is not None
        shown.add(option.group("text").casefold())
    if cursors != 1 or shown != set(TRUST_OPTIONS):
        return None
    return rows[-1]


def _exit_background_dialog_at(lines: list[str], footer_index: int) -> tuple[str, None, str] | None:
    if TRUST_FOOTER.fullmatch(lines[footer_index]) is None:
        return None
    block = _option_block(lines, footer_index)
    if block is None:
        return None
    top, options = block
    if tuple(option.casefold() for option in options) != EXIT_DIALOG_OPTIONS:
        return None
    header = next(
        (
            index
            for index in range(top - 1, max(-1, top - 1 - EXIT_DIALOG_HEADER_ROWS), -1)
            if EXIT_DIALOG_HEADER.fullmatch(lines[index])
        ),
        None,
    )
    if header is None:
        return None
    return "exit_background_work", None, "\n".join(lines[header : footer_index + 1])


def _trust_dialog_at(lines: list[str], footer_index: int) -> tuple[str, None, str] | None:
    if TRUST_FOOTER.fullmatch(lines[footer_index]) is None:
        return None
    block = _option_block(lines, footer_index)
    if block is not None:
        top, options = block
        shown = {option.casefold() for option in options}
        if not all(option in shown for option in TRUST_OPTIONS):
            return None
    else:
        top = _unnumbered_trust_options(lines, footer_index)
        if top is None:
            return None
    return "trust_dialog", None, "\n".join(lines[max(0, top - 5) : footer_index + 1])


def detect_prompt(text: str) -> tuple[str, str | None, str] | None:
    lines = text.splitlines()
    for marker_index in range(len(lines) - 1, -1, -1):
        line = lines[marker_index]
        countdown_match = AUTO_DENY_LINE.fullmatch(line)
        if countdown_match is not None:
            question_index = next(
                (
                    index
                    for index in range(marker_index - 1, -1, -1)
                    if QUESTION_LINE.fullmatch(lines[index])
                ),
                None,
            )
            if question_index is not None:
                start = max(0, question_index - 5)
                end = marker_index + 1
                if end < len(lines) and PERMISSION_FOOTER.fullmatch(lines[end]):
                    end += 1
                return "permission_auto_deny", countdown_match.group("countdown"), "\n".join(
                    lines[start:end]
                )

        dialog = (
            _permission_dialog_at(lines, marker_index)
            or _exit_background_dialog_at(lines, marker_index)
            or _trust_dialog_at(lines, marker_index)
        )
        if dialog is not None:
            return dialog

        if SELECTION_FOOTER.fullmatch(line) is None:
            continue
        option_index = next(
            (index for index in range(marker_index - 1, -1, -1) if SELECTION_OPTION.fullmatch(lines[index])),
            None,
        )
        if option_index is None:
            continue
        start = next(
            (index for index in range(option_index - 1, -1, -1) if TOP_BORDER.fullmatch(lines[index])),
            max(0, option_index - 3),
        )
        return "ask_user_question", None, "\n".join(lines[start : marker_index + 1])
    return None


def classify_capture(text: str) -> tuple[str, str, tuple[str, str | None, str] | None]:
    """(state, reason, detected) for one cleaned capture; first rule that holds."""
    if text == "":
        return "unknown", "capture_empty", None
    detected = detect_prompt(text)
    if detected is not None:
        return "blocked", detected[0], detected
    last = text.splitlines()[-1]
    # The footers carry FOOTER_HINTS, so a footer with a trailing hint is
    # still an unparsed dialog here.
    if any(
        pattern.fullmatch(last) is not None
        for pattern in (PERMISSION_FOOTER, TRUST_FOOTER, SELECTION_FOOTER)
    ):
        return "unknown", "dialog_unparsed", None
    return "clear", "-", None


def detect_send_guard_prompt(text: str) -> bool:
    return detect_prompt(text) is not None or SEND_GUARD_MARKER.search(text) is not None


def send_message_is_safe(message: str) -> bool:
    return (
        not re.search(r"[0-9]", message)
        and not message.startswith(("y", "Y", "n", "N"))
        and not any(unicodedata.category(character) == "Cc" for character in message)
        and (not message or not message[-1].isspace())
    )


PLAIN_RULE = re.compile(r"^[─━]+$")
INPUT_PREFIX = re.compile(r"^\s*(?:❯|>|›) ?")
WRAP_SPACE_GUARD_CELLS = 5
WRAP_AMBIGUOUS_SPACE = "pane_input_wrap_ambiguous_space"
WRAP_AMBIGUOUS_PADDING = "pane_input_wrap_ambiguous_padding"


def _single_cell(text: str) -> bool:
    """True when every character takes exactly one terminal cell."""
    return all(
        unicodedata.east_asian_width(character) not in ("W", "F")
        and unicodedata.category(character) not in ("Mn", "Me", "Cf", "Cc")
        for character in text
    )


def _word_wrapped_rows(
    expected: str, width: int, prefix_width: int, indent: int
) -> list[str] | None:
    """The row texts a word-wrapping pane of `width` cells shows for `expected`.

    The first row follows a prompt marker `prefix_width` cells wide, later rows
    start with `indent` blank cells. A space at a break is dropped. Returns
    None unless the rows, rejoined, spell
    `expected` exactly (so a double space at a break, which wrapping would
    collapse, is refused).
    """
    try:
        wrapped = textwrap.wrap(
            expected,
            width=width,
            initial_indent=" " * prefix_width,
            subsequent_indent=" " * indent,
            expand_tabs=False,
            replace_whitespace=False,
            fix_sentence_endings=False,
            break_long_words=True,
            drop_whitespace=True,
            break_on_hyphens=False,
        )
    except ValueError:
        return None
    if not wrapped:
        return None
    rows = [wrapped[0][prefix_width:]] + [row[indent:] for row in wrapped[1:]]
    position = 0
    for number, row in enumerate(rows):
        if not row or not expected.startswith(row, position):
            return None
        position += len(row)
        if number == len(rows) - 1:
            break
        if expected[position : position + 1] == " ":
            position += 1  # exactly one space; a second one fails the next row
    return rows if position == len(expected) else None


def _wrapped_input_result(
    lines: list[str], start: int, expected: str, width: object
) -> tuple[bool, str | None]:
    """Match wrapped input, returning a named reason for ambiguous captures.

    `width` is the pane's column count from the terminal itself, never inferred
    from the capture. Without it nothing can prove a wrap, so this refuses. The
    input region is every row between the prompt row and the rule row that
    closes the input box; all of it must be consumed and nothing else may be in
    it. A bordered box is not recognised: border characters are text here and
    must match, which they never do for a typed message.
    """
    if isinstance(width, bool) or not isinstance(width, int) or width < 1:
        return False, None
    if not _single_cell(expected):
        return False, None
    prefix = INPUT_PREFIX.match(lines[start])
    if prefix is None:
        return False, None
    end = next(
        (
            index
            for index in range(start + 1, len(lines))
            if PLAIN_RULE.fullmatch(lines[index].rstrip())
        ),
        None,
    )
    if end is None or len(lines[end].rstrip()) != width or end == start + 1:
        return False, None
    continuation = lines[start + 1 : end]
    indent = len(continuation[0]) - len(continuation[0].lstrip(" "))
    prefix_width = len(prefix.group(0))
    if indent >= width or prefix_width >= width:
        return False, None
    shown = [lines[start], *continuation]
    # A short captured row ending in blanks does not reveal whether those
    # blanks were typed or terminal padding.
    if any(len(row) < width and row.endswith(" ") for row in shown):
        return False, WRAP_AMBIGUOUS_PADDING

    # A word longer than a row would be split mid-word, and a split word looks
    # the same as a word whose space the wrap dropped; refuse rather than guess.
    if max(len(word) for word in expected.split(" ")) > width - max(prefix_width, indent):
        return False, None
    rows = _word_wrapped_rows(expected, width, prefix_width, indent)
    if rows is None or len(rows) != len(continuation) + 1:
        return False, None
    leads = [prefix.group(0)] + [" " * indent] * len(continuation)
    if not all(
        shown_row.rstrip() == (lead + row).rstrip()
        for shown_row, lead, row in zip(shown, leads, rows)
    ):
        return False, None

    # Spaces close to a right edge can disappear into word-wrap padding. Five
    # cells covers captures where a short next word could have occupied the
    # remaining cells, including the known alpha/beta/gamma ambiguity.
    for row, lead in zip(rows[:-1], leads[:-1]):
        occupied = len(lead)
        space_columns = [
            occupied + index for index, character in enumerate(row) if character == " "
        ]
        space_columns.append(occupied + len(row))  # the space dropped at this wrap
        if any(width - column <= WRAP_SPACE_GUARD_CELLS for column in space_columns):
            return False, WRAP_AMBIGUOUS_SPACE
    return True, None


def _input_line_result(
    text: str, expected: str, width: int | None = None
) -> tuple[bool, str | None]:
    lines = text.splitlines()
    for start in range(len(lines) - 1, -1, -1):
        match = INPUT_LINE.fullmatch(lines[start])
        if match is None:
            continue
        if match.group("text").rstrip() == expected:
            return True, None
        return _wrapped_input_result(lines, start, expected, width)
    return False, None


def input_line_shows(text: str, expected: str, width: int | None = None) -> bool:
    return _input_line_result(text, expected, width)[0]


def _width_from_size(data: object) -> int | None:
    """The one positive column count in `cmux surface size --json`, else None."""
    found: list[object] = []

    def walk(node: object, depth: int) -> None:
        if not isinstance(node, dict) or depth > 2:
            return
        for key, value in node.items():
            if key in ("cols", "columns"):
                found.append(value)
            else:
                walk(value, depth + 1)

    walk(data, 0)
    if not found or not all(
        isinstance(value, int) and not isinstance(value, bool) for value in found
    ):
        return None
    counts = set(found)
    width = counts.pop()
    return width if not counts and width > 0 else None


def pane_width(cmux: str, target: str, target_option: str = "--workspace") -> int | None:
    """The pane's column count from the terminal, or None when it cannot be read."""
    try:
        result = subprocess.run(
            cmux_call_surface_size(cmux, target_option, target),
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    try:
        return _width_from_size(json.loads(result.stdout))
    except ValueError:
        return None


def normalized_prompt(text: str) -> str:
    normalized = []
    for line in text.splitlines():
        countdown_match = AUTO_DENY_LINE.fullmatch(line)
        if countdown_match is not None:
            line = "".join(
                (countdown_match.group("prefix"), "<countdown>", countdown_match.group("suffix"))
            )
        if line.strip():
            normalized.append(re.sub(r"\s+", " ", line).strip())
    return "\n".join(normalized)


def capture_screen(
    cmux: str, target: str, target_option: str = "--workspace"
) -> tuple[str | None, str | None]:
    try:
        result = subprocess.run(
            cmux_call_read_screen(cmux, target_option, target, 200),
            check=False,
            capture_output=True,
            text=True,
        )
    except (OSError, UnicodeDecodeError) as exc:
        return None, str(exc)
    if result.returncode != 0:
        detail = next(
            (line.strip() for line in result.stderr.splitlines() if line.strip()),
            "command failed",
        )
        return None, detail
    return result.stdout, None


def check_capture(
    cmux: str,
    target: str,
    expected_input: str | None = None,
    rejected_input: str | None = None,
    target_option: str = "--workspace",
    require_idle: bool = False,
) -> int:
    captured, error = capture_screen(cmux, target, target_option)
    if error is not None:
        print(f"pane_capture_failed: {error}", file=sys.stderr)
        return 4
    cleaned = clean_capture(captured or "")
    if not cleaned:
        print("pane_capture_empty", file=sys.stderr)
        return 4
    if detect_send_guard_prompt(cleaned):
        print("pane_prompt_visible", file=sys.stderr)
        return 3
    if require_idle:
        idle, refusal = idle_top_level_input_status(cleaned)
        if expected_input is not None:
            # After typing, the input holds the typed text, so only an active
            # turn refuses here; the exact input match below still applies.
            if refusal == "pane_target_busy":
                print(refusal, file=sys.stderr)
                return 8
        elif not idle:
            print(refusal or "pane_target_not_idle", file=sys.stderr)
            return 8
    if expected_input is not None:
        matched, _ = _input_line_result(cleaned, expected_input)
        if not matched:
            # Only a row break needs the pane width, so ask for it only then.
            width = pane_width(cmux, target, target_option)
            matched, refusal = _input_line_result(cleaned, expected_input, width)
            if not matched:
                print(refusal or "pane_input_not_visible", file=sys.stderr)
                return 6
    if rejected_input is not None:
        for line in reversed(cleaned.splitlines()):
            input_match = INPUT_LINE.fullmatch(line)
            if input_match is None:
                continue
            shown_input = input_match.group("text").strip()
            if shown_input:
                reason = (
                    "pane_input_still_visible"
                    if shown_input == rejected_input
                    else "pane_other_input_visible"
                )
                print(reason, file=sys.stderr)
                return 8
            break
    return 0


def classify_exit_dialog(cmux: str, target: str, target_option: str = "--workspace") -> int:
    """0 when the target pane shows the exit-with-background-work dialog in full; 1 for any other pane; 4 when it cannot be read."""
    captured, error = capture_screen(cmux, target, target_option)
    if error is not None:
        print(f"pane_capture_failed: {error}", file=sys.stderr)
        return 4
    state, reason, _ = classify_capture(clean_capture(captured or ""))
    if (state, reason) == ("blocked", "exit_background_work"):
        print(reason)
        return 0
    return 1


LINEAGE_READ_RETRIES = 4
LINEAGE_READ_RETRY_DELAY = 1


def _read_tsv_strict(path: Path, minimum_fields: int) -> list[list[str]] | None:
    """Every row of a ledger, or None unless the whole file can be read.

    The file must decode as UTF-8, be empty or end in a newline (a last line
    without one may be a write still in progress), and every non-empty line must
    have at least `minimum_fields` tab-separated fields. Lines split on LF only,
    as the launcher's awk readers split them.
    """
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if text and not text.endswith("\n"):
        return None
    rows = [line.split("\t") for line in text.split("\n") if line]
    return rows if all(len(row) >= minimum_fields for row in rows) else None


def _read_lineage_tsv(path: Path, minimum_fields: int) -> list[list[str]] | None:
    """Allow a concurrent launcher append to finish, then fail closed as before.

    A ledger that does not exist is not mid-append, so it is never retried.
    """
    rows = _read_tsv_strict(path, minimum_fields)
    for _ in range(LINEAGE_READ_RETRIES):
        if rows is not None or not path.exists():
            break
        time.sleep(LINEAGE_READ_RETRY_DELAY)
        rows = _read_tsv_strict(path, minimum_fields)
    return rows


def _lineage_prefix(label: str) -> str | None:
    match = re.fullmatch(r"(.*\D)(\d+)", label)
    return match.group(1) if match is not None else None


def _is_lineage_successor(candidate: str, label: str) -> bool:
    label_match = re.fullmatch(r"(.*\D)(\d+)", label)
    candidate_match = re.fullmatch(r"(.*\D)(\d+)", candidate)
    return (
        label_match is not None
        and candidate_match is not None
        and candidate_match.group(1) == label_match.group(1)
        and int(candidate_match.group(2)) > int(label_match.group(2))
    )


def _close_label(label: str) -> str:
    prefix = (_lineage_prefix(label) or label).rstrip("._-")
    if prefix.startswith("roll-"):
        return f"close-{prefix.removeprefix('roll-')}"
    return f"close-{prefix}"


def _handoff_parent(brief: str) -> str | None:
    name = Path(brief).name
    if not name.startswith("handoff-") or not name.endswith(".txt"):
        return None
    return name[len("handoff-") : -len(".txt")]


# A launch whose identity last ended in one of these statuses never ran or was
# never watched; the launcher drops it too (effective_lifecycle_rows).
DEAD_LAUNCH_STATUSES = frozenset({"launch_refused", "transcript_missing", "watch_unarmed"})
# The lifecycle event the launcher appends for a seat right after the retire path
# typed /quit into it; no refusal before /quit writes it. The seat's own watch
# scratch is writable by the seat, so the row is not forgery-proof (see
# WATCH-MUTE-LAUNCHER-SIGNAL1).
QUIT_SENT_EVENT = "quit-sent"
# The row the launcher appends when retire refuses after it wrote a `quit-sent`
# row: the seat is still live, so the owner pings come back. Same 13-field shape
# as `quit-sent`, with the refusal token in the fourth field and "-" elsewhere.
QUIT_REFUSED_EVENT = "quit-refused"
QUIT_REFUSED_TOKEN = re.compile(r"launch_seat_[a-z0-9_]+")
SEAT_WORKSPACE = re.compile(r"workspace:\d+")
SEAT_PID = re.compile(r"\d+")


def _is_seat_identity(workspace: str, pid: str) -> bool:
    """Whether a ledger row names a seat: a workspace and a pid of a launch's shape.

    The launcher writes rows before any process exists (new_workspace_failed,
    session_ambiguous, not_ready, a launch_refused with no pid); those never get
    a lifecycle row, so they are never a launch, whatever their status.
    """
    return SEAT_WORKSPACE.fullmatch(workspace) is not None and SEAT_PID.fullmatch(pid) is not None


def _lineage_members(
    label: str,
    live: list[tuple[str, str, str, str]],
    acknowledgements: list[tuple[str, str]],
) -> set[str]:
    """The label and every live launch linked to it, whether or not it has a launch row."""
    live_labels = {candidate for candidate, _, _, _ in live}
    members = {label}
    close_label = _close_label(label)
    changed = True
    while changed:
        changed = False
        for predecessor, successor in acknowledgements:
            if predecessor in members and successor in live_labels and successor not in members:
                members.add(successor)
                changed = True
        for candidate, _, kind, brief in live:
            if candidate in members:
                continue
            parent = _handoff_parent(brief)
            if (
                (kind in ("continuation", "CLOSE") and parent in members)
                or (kind == "continuation" and _is_lineage_successor(candidate, label))
                or (kind == "CLOSE" and parent is None and candidate == close_label)
            ):
                members.add(candidate)
                changed = True
    return members


def recorded_lineage(
    lifecycle_root: Path, label: str, uuid: str | None = None
) -> tuple[list[str] | None, str]:
    """The recorded lineage's workspaces, or None and the input that could not be placed.

    With `uuid` (a watcher armed by the workspace UUID), the original launch
    is scanned by that UUID and left out here by its launch identity: the
    label's own launch rows and any launch row that recorded the UUID. A
    concurrent retire can reassign its short ref to another seat. Every other
    member (a successor, a CLOSE seat) is kept, also one that now holds the
    original launch's short ref.

    Every lifecycle launch and every ledger launch is a live member, a live launch
    outside the lineage, a dead launch, or one that cannot be placed. The two
    ledgers are written separately, so a read between the writes, or a ledger cut
    on a row boundary, shows a launch in one of them only; when such a launch may
    belong to the lineage, the lineage cannot be known in full. A launch in
    seat-lifecycle.tsv only has lost the ledger row that names its kind and its
    handoff parent, and no other record places it outside the lineage, so it is
    never placed.
    """
    lifecycle_rows = _read_lineage_tsv(
        lifecycle_root / "seat-lifecycle.tsv", minimum_fields=13
    )
    if lifecycle_rows is None:
        return None, "seat-lifecycle.tsv unreadable"
    # The launcher's validator accepts rows written before wrap_override (11 fields).
    ledger_rows = _read_lineage_tsv(
        lifecycle_root / "launch-ledger.tsv", minimum_fields=11
    )
    if ledger_rows is None:
        return None, "launch-ledger.tsv unreadable"

    # The last ledger row of a seat identity holds its status, as the launcher reads it.
    records: dict[tuple[str, str, str, str], tuple[str, str, str]] = {}
    for row in ledger_rows:
        if _is_seat_identity(row[7], row[8]):
            records[(row[2], row[5], row[7], row[8])] = (row[1], row[6], row[9])

    live: list[tuple[str, str, str, str]] = []
    live_identities: list[tuple[str, str, str, str]] = []
    half: list[str] = []
    lifecycle_identities = set()
    for row in lifecycle_rows:
        if row[1] != "launch" or SEAT_WORKSPACE.fullmatch(row[5]) is None:
            continue
        identity = (row[3], row[4], row[5], row[7])
        lifecycle_identities.add(identity)
        record = records.get(identity)
        if record is None:
            half.append(row[2])
        elif record[2] not in DEAD_LAUNCH_STATUSES:
            live.append((row[2], row[5], record[0], record[1]))
            live_identities.append(identity)
    acknowledgements = [
        (row[2], row[10])
        for row in lifecycle_rows
        if row[1] == "ack" and row[10] not in ("", "-")
    ]
    members = _lineage_members(label, live, acknowledgements)

    if half:
        return None, f"{half[0]} is in seat-lifecycle.tsv only"
    for identity, (kind, brief, status) in records.items():
        if identity in lifecycle_identities or status in DEAD_LAUNCH_STATUSES:
            continue
        # The lineage admits no other kind, so such a launch is placed outside it.
        if kind not in ("continuation", "CLOSE"):
            continue
        parent = _handoff_parent(brief)
        if parent is None or parent in members or _title_matches_lineage(parent, label):
            return None, f"{kind} on {identity[2]} is in launch-ledger.tsv only"

    # The UUID-owned launch is left out by its launch identity, never by its
    # short ref: a retire can hand that ref to another lineage member (a
    # continuation), which is still scanned by it.
    uuid_launches: set[tuple[str, str, str, str]] = set()
    if uuid is not None:
        uuid_launches = {
            (row[3], row[4], row[5], row[7])
            for row in lifecycle_rows
            if row[1] == "launch" and (row[2] == label or row[10].lower() == uuid.lower())
        }
    return list(
        dict.fromkeys(
            workspace
            for (candidate, workspace, _, _), identity in zip(live, live_identities)
            if candidate in members and identity not in uuid_launches
        )
    ), ""


def _is_quit_refused_row(row: list[str]) -> bool:
    """A `quit-refused` row of exactly the launcher's shape: 13 fields, a token, "-" elsewhere."""
    return (
        len(row) == 13
        and QUIT_REFUSED_TOKEN.fullmatch(row[3]) is not None
        and all(field == "-" for field in row[4:])
    )


def retire_started(lifecycle_root: Path, label: str) -> bool:
    """True when the label's latest quit row in seat-lifecycle.tsv is a `quit-sent`.

    The launcher's retire path (both `retire` and `accept-handoff`) appends that
    row right after `/quit` was typed and submitted into the seat, and on no path
    that refuses before it. So the row proves one thing: a /quit was sent to this
    label. It does not prove the seat exited. An `ack` row proves nothing here,
    because retire can still refuse after it. When retire refuses after the
    `quit-sent` row, it appends a `quit-refused` row for the same label, and the
    latest row of the two wins: quit-sent then quit-refused is pinging,
    quit-refused then quit-sent is muted. A `quit-refused` row of another shape
    lifts nothing. The ledger must be readable in full (a missing, cut-short or
    non-UTF-8 file is not): then the watcher keeps watching and pinging.
    """
    lifecycle_rows = _read_tsv_strict(lifecycle_root / "seat-lifecycle.tsv", minimum_fields=13)
    if lifecycle_rows is None:
        return False
    muted = False
    for row in lifecycle_rows:
        if row[2] != label:
            continue
        if row[1] == QUIT_SENT_EVENT:
            muted = True
        elif row[1] == QUIT_REFUSED_EVENT and _is_quit_refused_row(row):
            muted = False
    return muted


def recorded_workspaces(lifecycle_root: Path, label: str) -> list[str] | None:
    """The recorded lineage's workspaces, or None when they cannot be known in full."""
    return recorded_lineage(lifecycle_root, label)[0]


def _title_matches_lineage(title: str, label: str) -> bool:
    return title in (label, _close_label(label)) or _is_lineage_successor(title, label)


def title_matched_workspaces(cmux: str, label: str) -> list[str] | None:
    """The workspaces whose title is in the lineage, or None when the list cannot be read."""
    return _title_listing(cmux, label)[0]


def _title_listing(
    cmux: str, label: str, skip_own: bool = False
) -> tuple[list[str] | None, str]:
    """(workspaces, error text): the lineage's titled workspaces, or None and why the list failed.

    With skip_own (a watcher armed by the workspace UUID), the workspace titled
    exactly the label, the UUID's own short ref, is left out.
    """
    try:
        result = subprocess.run(
            cmux_call_workspace_list(cmux),
            check=False,
            capture_output=True,
        )
    except OSError as exc:
        return None, str(exc)
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace")
        return None, next((line.strip() for line in stderr.splitlines() if line.strip()), "")
    try:
        listing = result.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None, ""
    workspaces = []
    for line in listing.splitlines():
        # A blank row is decided on the raw line, before the active marker is
        # removed: a marker-only row is not blank, and it does not parse.
        if not line.strip():
            continue
        fields = line.lstrip("* ").split()
        # A row that cannot be parsed may be a lineage workspace, so the
        # listing is not read in full.
        if len(fields) < 2 or not re.fullmatch(r"workspace:\d+", fields[0]):
            return None, ""
        if _title_matches_lineage(fields[1], label) and not (skip_own and fields[1] == label):
            workspaces.append(fields[0])
    return list(dict.fromkeys(workspaces)), ""


def discover_workspaces(
    cmux: str, workspace: str, lifecycle_root: Path | None, label: str
) -> tuple[list[str], tuple[str, str] | None]:
    """The workspaces to scan, and (reason, detail) when the lineage was not discovered in full.

    A watcher armed by the workspace UUID scans that UUID in place of its own
    short ref, and every other lineage member by its short ref.
    """
    uuid = workspace if WORKSPACE_UUID.fullmatch(workspace) is not None else None
    if lifecycle_root is None:
        discovered, error = _title_listing(cmux, label, skip_own=uuid is not None)
        failure = (
            ("workspace_list_failed", f"cmux workspace list: {error}" if error else "cmux workspace list")
            if discovered is None
            else None
        )
    else:
        discovered, detail = recorded_lineage(lifecycle_root, label, uuid)
        failure = ("lineage_unreadable", detail) if discovered is None else None
    return list(dict.fromkeys([workspace, *(discovered or [])])), failure


def _active_prompts(state_path: Path, legacy_workspace: str) -> tuple[dict[str, str], bool]:
    try:
        lines = state_path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}, False
    except UnicodeDecodeError:
        print(
            f"launch-seat watch: prompt state is not valid UTF-8: {state_path}",
            file=sys.stderr,
        )
        return {}, True

    active = {}
    legacy = False
    for line in lines:
        fields = line.split("\t")
        if len(fields) == 2 and re.fullmatch(PANE_KEY, fields[0]):
            active[fields[0]] = fields[1]
        elif len(fields) == 1 and re.fullmatch(r"[0-9a-f]{64}", fields[0]):
            active.setdefault(legacy_workspace, fields[0])
            legacy = True
    return active, legacy


def _write_active_prompts(state_path: Path, active: dict[str, str]) -> None:
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=state_path.parent,
            prefix=f".{state_path.name}.",
            delete=False,
        ) as state:
            temporary_path = Path(state.name)
            for workspace, digest in sorted(active.items()):
                state.write(f"{workspace}\t{digest}\n")
            state.flush()
            os.fsync(state.fileno())
        os.replace(temporary_path, state_path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def next_ask_path(scratch: Path) -> Path:
    number = 1
    while (scratch / f"ask-{number}.md").exists():
        number += 1
    return scratch / f"ask-{number}.md"


def write_ask(path: Path, label: str, prompt_class: str, text: str, countdown: str | None) -> None:
    shown = "\n".join(text.splitlines()[-40:])
    fields = [
        f"Seat label: {label}",
        f"Prompt class: {prompt_class}",
        f"Countdown: {countdown or 'none'}",
        f"Timestamp: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "",
        "Captured prompt:",
        "```text",
        shown,
        "```",
        "",
    ]
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write("\n".join(fields))


def notify(notifier: str | None, label: str, prompt_class: str, text: str) -> bool:
    """Send the blocked-prompt ping; True only when the notifier ran and exited 0."""
    if notifier is None:
        return False
    try:
        result = subprocess.run(
            [
                notifier,
                f"{label} is waiting on a {prompt_class} prompt",
                "--why",
                "unblocks the unattended terminal",
                "--source",
                label,
            ],
            input=text,
            text=True,
            check=False,
        )
    except OSError as exc:
        print(f"launch-seat watch: prompt notification failed for {label}: {exc}", file=sys.stderr)
        return False
    return result.returncode == 0


def run_notifier(argv: list[str], timeout: float) -> int:
    """Run a notifier with empty stdin and return its exit status.

    The notifier runs in a process group of its own. At the timeout the whole
    group is killed, so a child that would still send after the watcher counted
    the ping failed is stopped with it; the TimeoutExpired is then re-raised.
    """
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, text=True, start_new_session=True)
    try:
        process.communicate(input="", timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        raise
    return process.returncode


def notify_unknown(notifier: str, label: str, reason: str, workspace: str) -> bool:
    """Send the per-seat unknown ping; True only when the notifier ran and exited 0 in time."""
    if workspace == LINEAGE_KEY:
        message = (
            f"{label} lineage scan is incomplete ({reason}); "
            "successor panes may be unscanned and its idle check is held"
        )
        why = "a lineage the watcher cannot read in full is never reported idle"
    elif workspace == WATCHER_KEY:
        message = f"{label} watcher cannot read its own pane status ({reason}); its idle check is held"
        why = "a seat whose watcher cannot read its status is never reported idle"
    else:
        message = f"{label} pane cannot be read ({reason}) on {workspace}; its idle check is held"
        why = "a pane the watcher cannot read is never reported idle"
    try:
        returncode = run_notifier(
            [notifier, message, "--why", why, "--source", label], UNKNOWN_NOTIFY_TIMEOUT_SECONDS
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"launch-seat watch: prompt notification failed for {label}: {exc}", file=sys.stderr)
        return False
    if returncode != 0:
        print(
            f"launch-seat watch: prompt notification failed for {label}: exit {returncode}",
            file=sys.stderr,
        )
        return False
    return True


def _owed_detail(window: str) -> str:
    """The permission question in a prompt window, else its first non-rule line."""
    rows = [_strip_border(line) for line in window.splitlines()]
    for index, row in enumerate(rows):
        if QUESTION_START.match(row) is None:
            continue
        for end in range(index, min(index + QUESTION_MAX_ROWS, len(rows))):
            if not rows[end]:
                break
            if rows[end].endswith("?"):
                question = " ".join(rows[index : end + 1])
                if PERMISSION_QUESTION.fullmatch(question) is not None:
                    return question
                break
    return next((row for row in rows if row and BOX_RULE.fullmatch(row) is None), "")


def _owed_record(event: str, workspace: str, reason: str, key: str, detail: str) -> bytes:
    field = " ".join(f"{workspace} {reason} {key} {detail}".split())
    encoded = field.encode("utf-8")
    if len(encoded) > OWED_FIELD_BYTES:
        field = encoded[:OWED_FIELD_BYTES].decode("utf-8", errors="ignore")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{stamp}\t{event}\t{field}\n".encode("utf-8")


def owed_line_kind(raw: bytes) -> tuple[str, re.Match[str] | None]:
    """Classify one complete pane-episodes.log line (without its LF).

    A line whose final tab-separated field is `torn_line` is a write that was
    cut short and later closed; it is skipped by name, wherever the cut fell
    and whether or not the fragment decodes.
    """
    if raw.rsplit(b"\t", 1)[-1] == OWED_TORN_FIELD:
        return "torn_line", None
    try:
        line = raw.decode("utf-8")
    except UnicodeDecodeError:
        return "other", None
    match = OWED_PANE_RECORD.fullmatch(line)
    return ("pane_record", match) if match is not None else ("other", None)


def _read_owed(path: Path) -> tuple[dict[str, tuple[str, str, str, str]], bool] | None:
    """The last pane record per workspace, and whether the log ends in a torn line.

    None when the log exists but cannot be read.
    """
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {}, False
    except OSError:
        return None
    chunks = []
    try:
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    data = b"".join(chunks)
    complete, newline, tail = data.rpartition(b"\n")
    last: dict[str, tuple[str, str, str, str]] = {}
    offset = 0
    for raw in (complete + newline).split(b"\n")[:-1]:
        kind, match = owed_line_kind(raw)
        if kind == "pane_record" and match is not None:
            last[match.group("workspace")] = (
                match.group("event"),
                match.group("reason"),
                match.group("key"),
                f"{offset}:{match.group('stamp')}",
            )
        offset += len(raw) + 1
    return last, bool(tail)


def _append_owed(path: Path, payload: bytes) -> str | None:
    """Append with one os.write; the error text, or None when every byte landed."""
    try:
        descriptor = os.open(
            path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
    except OSError as exc:
        return str(exc)
    try:
        written = os.write(descriptor, payload)
    except OSError as exc:
        return str(exc)
    finally:
        os.close(descriptor)
    if written != len(payload):
        return f"short write ({written} of {len(payload)} bytes)"
    return None


def _now() -> int:
    override = os.environ.get(NOW_ENV)
    if override is not None and override.isdigit():
        return int(override)
    return int(time.time())


def host_outage_cause(reason: str, detail: str) -> str | None:
    """The named host-outage cause of a cmux failure, or None when it is the seat's own.

    Only a failed pane read or a failed workspace listing can be the socket's
    fault, and only when its own error text names the socket.
    """
    if reason not in ("capture_failed", "workspace_list_failed"):
        return None
    lowered = detail.lower()
    for name, pattern in HOST_OUTAGE_PATTERNS:
        if pattern.search(lowered) is not None:
            return name
    return None


def _host_state_dir() -> Path:
    override = os.environ.get(HOST_STATE_DIR_ENV)
    if override:
        return Path(override)
    return Path.home() / ".local" / "state" / "claude-toolkit"


HostMarker = tuple[int, int, int, int, int, int]


def _read_host_marker(directory: Path) -> HostMarker | None:
    """(first, last, polls, pinged, claimed, claimant) of the marker; None when absent.

    claimed and claimant are 0 unless pinged is 2. ValueError when the file is not one valid row.
    """
    try:
        descriptor = os.open(directory / HOST_OUTAGE_MARKER, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as handle:
        raw = handle.read(256)
    match = HOST_OUTAGE_ROW.fullmatch(raw.decode("utf-8", errors="replace"))
    if match is None:
        raise ValueError("host outage marker is not a valid row")
    pinged = int(match.group("pinged"))
    if (pinged == 2) != (match.group("claimed") is not None):
        raise ValueError("host outage marker claim fields do not match its state")
    return (
        int(match.group("first")),
        int(match.group("last")),
        int(match.group("polls")),
        pinged,
        int(match.group("claimed") or 0),
        int(match.group("claimant") or 0),
    )


def _marker_is_fresh(marker: HostMarker | None, now: int) -> bool:
    if marker is None:
        return False
    first, last = marker[0], marker[1]
    return first <= last <= now + HOST_OUTAGE_SKEW_SECONDS and now - last <= HOST_OUTAGE_WINDOW_SECONDS


def _write_host_marker(directory: Path, marker: HostMarker) -> None:
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=directory, prefix=f".{HOST_OUTAGE_MARKER}.", delete=False
        ) as handle:
            temporary_path = Path(handle.name)
            row = "v2\t{}\t{}\t{}\t{}".format(*marker[:4])
            if marker[3] == 2:
                row += "\t{}\t{}".format(*marker[4:])
            handle.write(row + "\n")
        os.replace(temporary_path, directory / HOST_OUTAGE_MARKER)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def claim_host_outage(label: str, send: Callable[[], bool]) -> str:
    """Count one sighting of the current host outage and ping it once: "pinged", "waiting", "retry" or "error".

    Every watcher on the machine counts its sightings in one marker under a
    host-wide lock. The ping is owed on the first sighting at which the outage
    has been seen on at least HOST_OUTAGE_PING_MIN_POLLS polls spanning
    HOST_OUTAGE_PING_MIN_SECONDS from its first sighting. The watcher that finds
    it owed marks the marker as claimed (its process and the time) under the
    lock, releases the lock, and only then runs `send`, so a slow notifier never
    stalls the other watchers; a claim younger than the notifier timeout plus a
    margin covers the ping for them, and an older one is owed again (its
    claimant died). The marker is marked pinged only after `send` returns True;
    a failed send puts the ping back to owed ("retry"). A marker that cannot be
    read or written is "error", and the caller falls back to the per-seat
    debounce. An unparsable marker is replaced by a new outage's first sighting
    and counted like any other: the repair never pings on its own, and a
    successful repair is never "error".
    """
    directory = _host_state_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        lock_descriptor = os.open(
            directory / HOST_OUTAGE_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
    except OSError as exc:
        print(f"launch-seat watch: host outage marker unavailable for {label}: {exc}", file=sys.stderr)
        return "error"
    with os.fdopen(lock_descriptor, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = _now()
        try:
            marker = _read_host_marker(directory)
        except ValueError as exc:
            print(f"launch-seat watch: host outage marker repaired for {label}: {exc}", file=sys.stderr)
            marker = None
        except OSError as exc:
            print(f"launch-seat watch: host outage marker unreadable for {label}: {exc}", file=sys.stderr)
            return "error"
        if marker is not None and _marker_is_fresh(marker, now):
            first, last, polls, pinged, claimed, claimant = marker
            last, polls = max(now, last), polls + 1
            if pinged == 2:
                age = now - claimed
                if -HOST_OUTAGE_SKEW_SECONDS <= age <= HOST_NOTIFY_TIMEOUT_SECONDS + HOST_CLAIM_MARGIN_SECONDS:
                    # Its claimant is still sending: the ping is covered.
                    try:
                        _write_host_marker(directory, (first, last, polls, 2, claimed, claimant))
                    except OSError as exc:
                        print(f"launch-seat watch: host outage marker not written for {label}: {exc}", file=sys.stderr)
                        return "error"
                    return "waiting"
                pinged = 0
        else:
            first, last, polls, pinged = now, now, 1, 0
        owed = (
            pinged == 0
            and polls >= HOST_OUTAGE_PING_MIN_POLLS
            and now - first >= HOST_OUTAGE_PING_MIN_SECONDS
        )
        mine = os.getpid()
        try:
            _write_host_marker(
                directory, (first, last, polls, 2, now, mine) if owed else (first, last, polls, pinged, 0, 0)
            )
        except OSError as exc:
            print(f"launch-seat watch: host outage marker not written for {label}: {exc}", file=sys.stderr)
            return "error"
        if not owed:
            return "waiting"
        # The notifier runs outside the lock; the claim above keeps the others from sending.
        fcntl.flock(lock, fcntl.LOCK_UN)
        sent = send()
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            current = _read_host_marker(directory)
            if current is not None and current[3] == 2 and (current[4], current[5]) == (now, mine):
                # Still this watcher's claim: settle it. Anything else is another
                # watcher's or a newer outage's marker, which this send must not overwrite.
                _write_host_marker(
                    directory, (current[0], current[1], current[2], 1 if sent else 0, 0, 0)
                )
        except (OSError, ValueError) as exc:
            print(f"launch-seat watch: host outage marker not settled for {label}: {exc}", file=sys.stderr)
            return "pinged" if sent else "error"
        return "pinged" if sent else "retry"


def notify_host_outage(notifier: str, label: str, cause: str) -> bool:
    """Send the one host-outage ping; True only when the notifier ran and exited 0."""
    message = (
        f"cmux is not responding on this machine ({cause}); "
        f"{label} and every other seat watcher cannot read panes, and their idle checks are held"
    )
    try:
        returncode = run_notifier(
            [
                notifier,
                message,
                "--why",
                "a pane the watcher cannot read is never reported idle",
                "--source",
                label,
            ],
            HOST_NOTIFY_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"launch-seat watch: host outage notification failed for {label}: {exc}", file=sys.stderr)
        return False
    if returncode != 0:
        print(
            f"launch-seat watch: host outage notification failed for {label}: exit {returncode}",
            file=sys.stderr,
        )
        return False
    return True


def _read_unknown_episodes(path: Path) -> dict[str, tuple[int, int, int, int]]:
    """workspace -> (first, last, polls, pinged). Absent file is empty; OSError (or undecodable text, as OSError) propagates."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError as exc:
        raise OSError(f"episode state is not valid UTF-8: {exc}") from exc
    episodes = {}
    for line in lines:
        fields = line.split("\t")
        if len(fields) == 5 and all(field.isdigit() for field in fields[1:]):
            episodes[fields[0]] = tuple(int(field) for field in fields[1:])
    return episodes


def _write_unknown_episodes(path: Path, episodes: dict[str, tuple[int, int, int, int]]) -> None:
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            temporary_path = Path(handle.name)
            for workspace, (first, last, polls, pinged) in sorted(episodes.items()):
                handle.write(f"{workspace}\t{first}\t{last}\t{polls}\t{pinged}\n")
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _end_unknown_episode(scratch: Path, workspace: str, label: str) -> bool:
    """End a workspace's unknown episode; False when the state could not be read or the reset not written.

    A stale episode left standing would suppress the next episode's ping, so
    the caller keeps the scan unknown until this returns True.
    """
    path = scratch / UNKNOWN_EPISODES_NAME
    try:
        episodes = _read_unknown_episodes(path)
    except OSError as exc:
        print(f"launch-seat watch: unknown-pane episode state unreadable for {label}: {exc}", file=sys.stderr)
        return False
    if workspace not in episodes:
        return True
    del episodes[workspace]
    try:
        _write_unknown_episodes(path, episodes)
    except OSError as exc:
        print(f"launch-seat watch: unknown-pane episode reset not written for {label}: {exc}", file=sys.stderr)
        return False
    return True


def _note_unknown_poll(scratch: Path, workspace: str, label: str) -> bool | None:
    """Track one unknown poll of a workspace's episode; True when this poll owes the ping.

    None when the episode state cannot be read: the helper cannot debounce, and
    the caller reports episode_state_failed so the launcher pings once per hold.

    The episode is keyed by the workspace (or `lineage` / `watcher`) alone, so a
    capture_failed poll between two dialog_unparsed polls is the same episode.
    The ping is owed once, on the first poll at which the episode has failed at
    least UNKNOWN_PING_MIN_POLLS times over at least UNKNOWN_PING_MIN_SECONDS.
    A state write error owes the ping (fail closed).
    """
    path = scratch / UNKNOWN_EPISODES_NAME
    try:
        episodes = _read_unknown_episodes(path)
    except OSError as exc:
        print(f"launch-seat watch: unknown-pane episode state unreadable for {label}: {exc}", file=sys.stderr)
        return None
    now = _now()
    current = episodes.get(workspace)
    if (
        current is None
        or now - current[1] > UNKNOWN_EPISODE_GAP_SECONDS
        or current[1] > now + HOST_OUTAGE_SKEW_SECONDS
    ):
        current = (now, now, 0, 0)
    first, _, polls, pinged = current
    polls += 1
    owed = (
        pinged == 0
        and polls >= UNKNOWN_PING_MIN_POLLS
        and now - first >= UNKNOWN_PING_MIN_SECONDS
    )
    # An owed ping is not recorded as sent here: the caller settles it after the
    # notifier succeeds, so a failed ping stays owed and the next poll retries it.
    episodes[workspace] = (first, now, polls, pinged)
    try:
        _write_unknown_episodes(path, episodes)
    except OSError as exc:
        print(f"launch-seat watch: unknown-pane episode state not written for {label}: {exc}", file=sys.stderr)
        return True
    return owed


def _settle_unknown_ping(scratch: Path, workspace: str, label: str) -> None:
    """Record that a workspace's owed ping was sent; a failure here leaves it owed (the next poll pings again)."""
    path = scratch / UNKNOWN_EPISODES_NAME
    try:
        episodes = _read_unknown_episodes(path)
        current = episodes.get(workspace)
        if current is None:
            return
        episodes[workspace] = (current[0], current[1], current[2], 1)
        _write_unknown_episodes(path, episodes)
    except OSError as exc:
        print(f"launch-seat watch: unknown-pane ping not recorded for {label}: {exc}", file=sys.stderr)


def _ping_unknown(
    scratch: Path, workspace: str, label: str, notifier: str | None, reason: str, detail: str
) -> bool:
    """Ping an unknown poll when it is owed; False when the episode state is unreadable (nothing sent).

    A None notifier is a seat whose ledger holds a `quit-sent` row: nothing is sent, and
    neither the seat's debounce nor the host-outage claim is touched, so the
    successor's watcher still owes and sends its own.
    """
    if notifier is None:
        return True
    cause = host_outage_cause(reason, detail)
    if cause is not None:
        outcome = claim_host_outage(label, lambda: notify_host_outage(notifier, label, cause))
        if outcome != "error":
            return True
        # An unusable host marker never silences this seat: it falls back to the
        # per-seat debounce below, so it still pings, once per episode.
    owed = _note_unknown_poll(scratch, workspace, label)
    if owed is None:
        return False
    if owed and notify_unknown(notifier, label, reason, workspace):
        _settle_unknown_ping(scratch, workspace, label)
    return True


def deliver_episode(
    scratch: Path,
    workspace: str,
    label: str,
    notifier: str,
    state: str,
    reason: str,
    key: str,
    detail: str,
) -> tuple[str, str]:
    """Record a change of pane state in pane-episodes.log, the only record of pane episodes.

    Runs under the caller's prompt-state lock. A record is appended only when the
    workspace's last parsed record differs from it. A log that ends in a torn
    line is closed with a `torn_line` field on every scan that finds it, even
    when no record is due, and that scan is unknown, never clear.
    """
    path = scratch / PANE_EPISODES_LOG_NAME
    owed = _read_owed(path)
    if owed is None:
        print(f"launch-seat watch: owed log unreadable for {label}: {path}", file=sys.stderr)
        return "unknown", "owed_read_failed"
    last, torn = owed
    previous = last.get(workspace)
    record = None
    state_unreadable = False
    if state != "unknown" and not _end_unknown_episode(scratch, workspace, label):
        # A clear or blocked poll ends the seat's unknown episode. A blocked
        # prompt is pinged by `tick` on its first poll, never debounced here.
        # Until the reset lands the scan stays unknown, and the next poll retries it.
        return "unknown", "episode_state_failed"
    if state == "clear":
        if previous is not None and previous[0] != "pane_clear":
            record = _owed_record("pane_clear", workspace, previous[1], "-", "")
    else:
        event = "pane_blocked" if state == "blocked" else "pane_unknown"
        if state == "unknown":
            state_unreadable = not _ping_unknown(scratch, workspace, label, notifier, reason, detail)
        if not (previous is not None and previous[:3] == (event, reason, key)):
            record = _owed_record(event, workspace, reason, key, detail)
    # The poll's episode state is unreadable: the log still records it, but the
    # scan reports episode_state_failed so the launcher pings once for the hold.
    shown = ("unknown", "episode_state_failed") if state_unreadable else (state, reason)
    if not torn and record is None:
        return shown
    payload = (OWED_TORN_MARK if torn else b"") + (record or b"")
    error = _append_owed(path, payload)
    if error is not None:
        print(f"launch-seat watch: owed log append failed for {label}: {error}", file=sys.stderr)
        return "unknown", "owed_write_failed"
    if torn:
        print(
            f"launch-seat watch: owed log ended in a torn line; it is marked torn_line and skipped: {path}",
            file=sys.stderr,
        )
        return "unknown", "owed_torn_line"
    return shown


LANE_ASK = re.compile(r"ask-(?P<number>[1-9]\d*)\.md")


def _lane_ask_candidates(root: Path) -> list[Path]:
    directories = [root]
    try:
        directories.extend(
            path
            for path in root.iterdir()
            if not path.name.startswith("watch-")
            and not path.is_symlink()
            and path.is_dir()
        )
    except OSError as exc:
        print(f"launch-seat watch: lane scratch scan failed for {root}: {exc}", file=sys.stderr)
        return []

    candidates = []
    for directory in directories:
        try:
            entries = directory.iterdir()
            candidates.extend(
                path
                for path in entries
                if LANE_ASK.fullmatch(path.name)
                and not path.is_symlink()
                and path.is_file()
            )
        except OSError as exc:
            print(
                f"launch-seat watch: lane scratch scan failed for {directory}: {exc}",
                file=sys.stderr,
            )
    return sorted(candidates, key=lambda path: str(path.relative_to(root)))


def _read_lane_state(
    state_path: Path,
) -> dict[str, dict[str, list[str] | str | None]] | None:
    try:
        value = json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(
            f"launch-seat watch: lane ask state is unreadable: {state_path}: {exc}",
            file=sys.stderr,
        )
        return None
    if not isinstance(value, dict) or value.get("version") != 1:
        print(f"launch-seat watch: lane ask state is invalid: {state_path}", file=sys.stderr)
        return None
    asks = value.get("asks")
    if not isinstance(asks, dict) or any(
        not isinstance(relative, str)
        or not isinstance(entry, dict)
        or not isinstance(entry.get("sha256"), list)
        or not all(
            isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
            for digest in entry["sha256"]
        )
        or "reply_baseline_sha256" not in entry
        or "reply_sha256" not in entry
        or any(
            entry[field] is not None
            and (
                not isinstance(entry[field], str)
                or re.fullmatch(r"[0-9a-f]{64}", entry[field]) is None
            )
            for field in ("reply_baseline_sha256", "reply_sha256")
        )
        for relative, entry in asks.items()
    ):
        print(f"launch-seat watch: lane ask state is invalid: {state_path}", file=sys.stderr)
        return None
    return asks


def _write_lane_state(
    state_path: Path, asks: dict[str, dict[str, list[str] | str | None]]
) -> None:
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=state_path.parent,
            prefix=f".{state_path.name}.",
            delete=False,
        ) as state:
            temporary_path = Path(state.name)
            json.dump({"version": 1, "asks": asks}, state, sort_keys=True)
            state.write("\n")
            state.flush()
            os.fsync(state.fileno())
        os.replace(temporary_path, state_path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _lane_notice(relative: str, content: bytes) -> None:
    first = content.decode("utf-8", errors="replace").splitlines()
    print(f"{relative}: {first[0] if first else ''}")


def _notify_lane_ask(
    notifier: str, label: str, relative: str, content: bytes
) -> None:
    text = content.decode("utf-8", errors="replace")
    try:
        subprocess.run(
            [
                notifier,
                f"{label} is waiting on {relative}",
                "--why",
                "answers a lane-scratch ask",
                "--source",
                label,
            ],
            input=text,
            text=True,
            check=False,
        )
    except OSError as exc:
        print(f"launch-seat watch: lane ask notification failed for {label}: {exc}", file=sys.stderr)


def scan_lane_scratch_asks(
    root: Path, scratch: Path, label: str, notifier: str
) -> None:
    if root.resolve() == scratch.resolve():
        return
    candidates = _lane_ask_candidates(root)
    if not candidates:
        return

    scratch.mkdir(parents=True, exist_ok=True)
    state_path = root / ".lane-scratch-asks.json"
    lock_path = root / ".lane-scratch-asks.lock"
    with lock_path.open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        asks = _read_lane_state(state_path)
        if asks is None:
            return
        for ask_path in candidates:
            relative = str(ask_path.relative_to(root))
            try:
                content = ask_path.read_bytes()
            except OSError as exc:
                print(
                    f"launch-seat watch: lane ask is unreadable: {ask_path}: {exc}",
                    file=sys.stderr,
                )
                continue
            digest = hashlib.sha256(content).hexdigest()
            reply_path = ask_path.with_name(
                f"reply-{LANE_ASK.fullmatch(ask_path.name).group('number')}.md"
            )
            reply = None
            reply_digest = None
            if not reply_path.is_symlink() and reply_path.is_file():
                try:
                    reply = reply_path.read_bytes()
                    reply_digest = hashlib.sha256(reply).hexdigest()
                except OSError as exc:
                    print(
                        f"launch-seat watch: lane reply is unreadable: {reply_path}: {exc}",
                        file=sys.stderr,
                    )

            entry = asks.get(relative)
            if entry is None or digest not in entry["sha256"]:
                seen = [] if entry is None else entry["sha256"]
                entry = {
                    "sha256": [*seen, digest],
                    "reply_baseline_sha256": reply_digest if entry is not None else None,
                    "reply_sha256": None,
                }
                asks[relative] = entry
                _write_lane_state(state_path, asks)
                _lane_notice(relative, content)
                _notify_lane_ask(notifier, label, relative, content)

            if (
                reply is not None
                and reply_digest != entry["reply_baseline_sha256"]
                and entry["reply_sha256"] is None
            ):
                entry["reply_sha256"] = reply_digest
                _write_lane_state(state_path, asks)
                _lane_notice(str(reply_path.relative_to(root)), reply)


def tick(
    cmux: str,
    workspace: str,
    scratch: Path,
    label: str,
    notifier: str | None,
    legacy_workspace: str,
) -> tuple[str, str]:
    """Scan one workspace: ask once per distinct prompt, then deliver its episode."""
    captured, error = capture_screen(cmux, workspace)
    detected = None
    text = ""
    if error is not None:
        print(f"launch-seat watch: pane capture failed for {label}: {error}", file=sys.stderr)
        state, reason, detail = "unknown", "capture_failed", error
    else:
        text = clean_capture(captured or "")
        state, reason, detected = classify_capture(text)
        detail = text.splitlines()[-1] if state == "unknown" and text else ""
    key = "-"
    state_path = scratch / ".pane-prompt-hashes"
    asked_path = scratch / ".pane-prompt-asked"
    lock_path = scratch / ".pane-prompt-hashes.lock"
    scratch.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # An unknown scan neither reads nor writes the prompt state, so an
        # unreadable or empty capture never clears or re-arms an open prompt.
        if state == "clear":
            active, rewrite = _active_prompts(state_path, legacy_workspace)
            rewrite = active.pop(workspace, None) is not None or rewrite
            if rewrite:
                _write_active_prompts(state_path, active)
            asked, _ = _active_prompts(asked_path, legacy_workspace)
            if asked.pop(workspace, None) is not None:
                _write_active_prompts(asked_path, asked)
        elif state == "blocked" and detected is not None:
            prompt_class, countdown, prompt_text = detected
            digest = hashlib.sha256(normalized_prompt(prompt_text).encode()).hexdigest()
            key = digest[:16]
            detail = _owed_detail(prompt_text)
            active, rewrite = _active_prompts(state_path, legacy_workspace)
            if active.get(workspace) != digest:
                # A retiring seat (no notifier) gets no ask file and records
                # nothing: an ask would end its watch, the owner is not asked
                # about it, and a later `quit-refused` row must still find the
                # open prompt owed.
                if notifier is not None:
                    # The ask is written once per prompt; a failed ping is retried
                    # on the next poll without a second ask file.
                    asked, _ = _active_prompts(asked_path, legacy_workspace)
                    if asked.get(workspace) != digest:
                        write_ask(next_ask_path(scratch), label, prompt_class, text, countdown)
                        asked[workspace] = digest
                        _write_active_prompts(asked_path, asked)
                    # The prompt counts as sent only when a notifier succeeded.
                    if notify(notifier, label, prompt_class, text):
                        active[workspace] = digest
                        _write_active_prompts(state_path, active)
            elif rewrite:
                _write_active_prompts(state_path, active)
        return deliver_episode(scratch, workspace, label, notifier, state, reason, key, detail)


def deliver_key_episode(
    scratch: Path, record_key: str, label: str, notifier: str, state: str, reason: str, detail: str
) -> tuple[str, str]:
    """Deliver the episode of a key that is not a pane, under the lock `tick` holds."""
    scratch.mkdir(parents=True, exist_ok=True)
    with (scratch / ".pane-prompt-hashes.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return deliver_episode(scratch, record_key, label, notifier, state, reason, "-", detail)


def record_hold(scratch: Path, label: str, notifier: str, reason: str, workspace: str) -> int:
    """Record the launcher's own hold, or its end, under WATCHER_KEY; 0 when it landed."""
    state = "clear" if reason == "clear" else "unknown"
    try:
        _, outcome = deliver_key_episode(scratch, WATCHER_KEY, label, notifier, state, reason, workspace)
    except OSError as exc:
        print(f"launch-seat watch: watcher hold not recorded for {label}: {exc}", file=sys.stderr)
        return 1
    return 1 if outcome in ("owed_read_failed", "owed_write_failed", "episode_state_failed") else 0


def scan(
    cmux: str,
    workspace: str,
    scratch: Path,
    lifecycle_root: Path | None,
    label: str,
    notifier: str,
) -> tuple[str, str, str]:
    """Tick every discovered workspace, then the lineage; clear only when all are clear.

    Once /quit has been sent to the seat no owner ping is sent for it: panes are
    still read and pane-episodes.log still records each episode, but the notifier
    is withheld and the lane-ask scan (whose state the successor's watcher shares)
    is skipped. The status is `retired`, which the launcher reads as "keep
    watching, send nothing"; every lifecycle exit stays the launcher's.
    """
    muted = lifecycle_root is not None and retire_started(lifecycle_root, label)
    if muted:
        notifier = None
    elif lifecycle_root is not None:
        scan_lane_scratch_asks(lifecycle_root, scratch, label, notifier)
    status = ("clear", "-", workspace)
    candidates, failure = discover_workspaces(cmux, workspace, lifecycle_root, label)
    for candidate in candidates:
        state, reason = tick(cmux, candidate, scratch, label, notifier, workspace)
        if state != "clear" and status[0] == "clear":
            status = (state, reason, candidate)
    # An undiscovered lineage may hide a blocked successor, so the scanned panes
    # being clear does not make the lineage clear. The lineage is an episode of
    # its own on every scan, recorded and pinged as a pane's is.
    lineage = ("clear", "-", "") if failure is None else ("unknown", *failure)
    state, reason = deliver_key_episode(scratch, LINEAGE_KEY, label, notifier, *lineage)
    if state != "clear" and status[0] == "clear":
        status = (state, reason, workspace)
    return ("retired", "-", workspace) if muted else status


def write_status(path: Path, status: tuple[str, str, str]) -> None:
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write("\t".join(status) + "\n")
        os.replace(temporary_path, path)
        temporary_path = None
    except OSError as exc:
        print(f"launch-seat watch: pane status not written: {path}: {exc}", file=sys.stderr)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cmux")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--workspace")
    target.add_argument("--surface")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--check-message")
    parser.add_argument("--expect-input")
    parser.add_argument("--reject-input")
    parser.add_argument("--require-idle", action="store_true")
    parser.add_argument("--classify-exit-dialog", action="store_true")
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--lifecycle-scratch", type=Path)
    parser.add_argument("--label")
    parser.add_argument("--notifier")
    parser.add_argument("--status-file", type=Path)
    parser.add_argument("--record-hold", metavar="REASON")
    args = parser.parse_args()
    if args.record_hold is not None:
        if (
            args.check_only
            or args.check_message is not None
            or args.cmux is not None
            or args.lifecycle_scratch is not None
        ):
            parser.error(
                "--record-hold cannot be combined with --check-only, --check-message, --cmux, or --lifecycle-scratch"
            )
        if args.record_hold not in HOLD_REASONS:
            parser.error(f"--record-hold: unknown reason {args.record_hold}")
        if args.scratch is None or args.label is None or args.notifier is None:
            parser.error("--scratch, --label, and --notifier are required with --record-hold")
        return record_hold(
            args.scratch, args.label, args.notifier, args.record_hold, args.workspace or "-"
        )
    if args.check_message is not None:
        if args.check_only or args.cmux is not None or args.workspace is not None or args.surface is not None:
            parser.error("--check-message cannot be combined with capture options")
        return 0 if send_message_is_safe(args.check_message) else 7
    if args.cmux is None:
        parser.error("--cmux is required")
    if args.classify_exit_dialog:
        if args.check_only or (args.workspace is None and args.surface is None):
            parser.error("--classify-exit-dialog needs --workspace or --surface and no --check-only")
        option = "--surface" if args.surface is not None else "--workspace"
        return classify_exit_dialog(args.cmux, args.surface or args.workspace, option)
    if args.check_only:
        if args.workspace is None and args.surface is None:
            parser.error("--workspace or --surface is required with --check-only")
        if args.expect_input is not None and args.reject_input is not None:
            parser.error("--expect-input and --reject-input cannot be combined")
        target_option = "--surface" if args.surface is not None else "--workspace"
        return check_capture(
            args.cmux,
            args.surface or args.workspace,
            args.expect_input,
            args.reject_input,
            target_option,
            args.require_idle,
        )
    if args.workspace is None:
        parser.error("--workspace is required unless --check-only is used")
    if args.scratch is None or args.label is None or args.notifier is None:
        parser.error("--scratch, --label, and --notifier are required unless --check-only is used")
    status = scan(
        args.cmux,
        args.workspace,
        args.scratch,
        args.lifecycle_scratch,
        args.label,
        args.notifier,
    )
    if args.status_file is not None:
        write_status(args.status_file, status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
