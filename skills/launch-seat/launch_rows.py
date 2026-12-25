#!/usr/bin/env python3
"""launch_rows: the ROWS and ITEMS grammars and the bounded row-item runner.

Its callers are ``scripts/launch-seat.sh`` (a fresh launch's ROWS claims, a
continuation's ITEMS moves), ``scripts/roll-dispatch.sh`` (the pre-dispatch
claim) and ``skills/orchestrate/packet_writer.py`` (the ITEMS lint).

The launcher runs this file as ``python3 -I`` (never ``-c``): isolated mode puts
neither the working directory nor this file's directory on ``sys.path``, so
nothing is imported from a lane-writable directory. It imports only the
standard library; a toolkit module, if one is ever needed, is loaded by an
explicit absolute path with ``importlib.util.spec_from_file_location``.

Usage::

    launch_rows.py parse <brief> [--rows <value>] [--grammar rows]
    launch_rows.py parse <brief> --grammar items
    launch_rows.py run [--detail] --timeout <seconds> --helper <row-item> -- <verb> <ID> [args...]

parse
-----

Reads the brief through one descriptor, opened once with
``O_RDONLY|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC``; ``fstat`` on that descriptor must
show a regular file, and every byte comes from it. The path is never opened
again. The brief is read as bytes: nothing outside an opened line is decoded,
so a brief in any encoding parses, and an opened line must be ASCII.

A line opens the grammar when it starts with uppercase ``ROWS:`` at column 0,
the rule ``scripts/ledger-drift.py`` applies to the same brief. Any other
spelling is prose and is ignored, never refused: ``Rows:``, ``rows:``, an
indented ``ROWS:``, ``> ROWS:``, ``-ROWS:``, and a list bullet before it
(``- ROWS:``, ``* ROWS:``, ``+ ROWS:``). The rule is per line; a fence does not
hide a line. An opened line must then be exactly::

    ROWS: <id>(, <id>)*

with one space after the colon, a comma and exactly one space between ids, no
trailing comma, no empty slot and no status. ``<id>`` is
``[A-Za-z0-9][A-Za-z0-9._-]{0,199}``, never starting with ``rm-`` (any case)
and never round-suffixed (``-r<N>fix``, ``-r<N>reviewfix``, ``-r<N>cifix`` at
the end, or ``-fix-r<N>`` anywhere, any case): every id accepted here is one
row-item accepts. ``--rows <value>`` is parsed as the body of an opened line
(the text after ``ROWS: ``). Lines end at ``\\n``; a ``\\r`` is part of the line.

Checks, in this order, each refusing by the name shown (exit 2, the name alone
on stderr):

* ``--rows`` and an opened line both given: ``launch_seat_rows_conflict``
* more than one opened line: ``launch_seat_rows_line_duplicate``
* the body is empty or blank: ``launch_seat_rows_line_empty``
* not exactly one space after the colon: ``launch_seat_rows_line_spacing``
* a ``(`` or ``)``: ``launch_seat_rows_line_status``
* an empty slot (trailing, leading or doubled comma): ``launch_seat_rows_line_empty_slot``
* a separator other than ``, `` or whitespace inside an id slot:
  ``launch_seat_rows_line_spacing``
* a slot that is not id characters, or a non-ASCII byte:
  ``launch_seat_rows_line_malformed``
* an id over 200 characters, ``rm-`` or round-suffixed: ``launch_seat_rows_id_invalid``
* the same id twice: ``launch_seat_rows_id_repeated``

Exit 0 prints the ids, one per line (nothing when there is no opened line and
no ``--rows``). Exit 3, ``launch_seat_rows_brief_unsafe`` on stderr, when the
brief cannot be opened that way: its final component is a symbolic link
(``ELOOP``/``EMLINK``), a FIFO with no writer (``ENXIO``), any other open or
read error, or ``fstat`` shows anything but a regular file (a directory, a
FIFO, a device). Exit 64 on a usage error.

parse --grammar items
---------------------

The handoff packet's ``ITEMS:`` line, the grammar ``scripts/ledger-drift.py``
reads (its ``ITEMS_LINE`` and ``_items_near_miss``), ported here unchanged; a
test pins the two (and ``packet_writer.py``, which loads this file) to the same
ids and the same refusal reasons for the same lines. The packet is read through
the same checked descriptor as above and decoded as UTF-8 (an undecodable byte
is kept as a surrogate, so it can never match an id). Every line, split as
``str.splitlines`` splits, is accepted when it is exactly::

    ITEMS: <item>(, <item>)*
    <item> = <id>[ (<status>)]

``<id>`` is ``[A-Za-z0-9][A-Za-z0-9._-]*`` and ``<status>`` is one or more
characters other than ``(`` and ``)``; a status may hold ``, ``, and it is
never authority (the id is moved whatever it says). A line whose stripped text
matches ``(?i)^(?:[-*>]\\s*)?items\\s*:`` and is not accepted refuses by its
reason, printed as ``launch_seat_<reason>`` (exit 2): ``items_line_indent``,
``items_line_bullet``, ``items_line_prefix``, ``items_line_empty``,
``items_line_spacing``, ``items_line_empty_slot``, ``items_line_parens`` or
``items_line_malformed``. Any other line is prose. The ids of every accepted
line are printed one per line in order, each once. ``--rows`` is not taken
with this grammar (exit 64).

run
---

Runs ``<helper> <verb> <ID> [args...]`` in a new session (its own process
group), stdin from ``/dev/null``, stdout and stderr captured through pipes; it
creates no file. If the helper has not finished within ``--timeout`` seconds,
the whole group gets ``SIGTERM``, then after 2 s ``SIGKILL``; the direct child
is reaped and the group polled until it is gone, for at most 5 s more. Then it
prints exactly one line and exits 0::

    ok <rc> <item>
    fail <rc|-> <token>

The verb succeeds only when the exit code is 0, stdout's first line is exactly
row-item's status line for this verb and id (``<ID>`` or ``rm-<ID>``):
``written=<N> revision=<R>`` or ``no-op revision=<R>``, or under ``--check``
``check would-write=<N>`` or ``check no-op``; and no stderr line's first word
starts with ``row_item_``. row-item exits 0 on a finding too, so the exit code
alone never decides. On failure the token is the first ``row_item_*`` word on
stderr, else the word after ``finding`` on the status line, else ``timeout``
(the group was reaped) or ``timeout_unreaped`` (it was not), else
``unparsed``. A helper that cannot be started is ``unparsed``. Exit 64 on a
usage error.

``--detail`` adds one field to a ``row_item_held`` failure, the holder that
row-item's refusal line names (its second word), so a caller can say who holds
the item::

    fail <rc> row_item_held <holder>

``<holder>`` is that word when it is a row-item label
(``[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}``), else ``-``. Every other line is as
above.
"""
from __future__ import annotations

import os
import re
import signal
import stat
import subprocess
import sys
import time

EXIT_OK = 0
EXIT_GRAMMAR = 2
EXIT_UNSAFE = 3
EXIT_USAGE = 64

BRIEF_UNSAFE = "launch_seat_rows_brief_unsafe"
CONFLICT = "launch_seat_rows_conflict"
DUPLICATE = "launch_seat_rows_line_duplicate"
LINE_EMPTY = "launch_seat_rows_line_empty"
LINE_SPACING = "launch_seat_rows_line_spacing"
LINE_STATUS = "launch_seat_rows_line_status"
LINE_EMPTY_SLOT = "launch_seat_rows_line_empty_slot"
LINE_MALFORMED = "launch_seat_rows_line_malformed"
ID_INVALID = "launch_seat_rows_id_invalid"
ID_REPEATED = "launch_seat_rows_id_repeated"

OPENER = re.compile(rb"ROWS:")
SLOT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
ROUND_END_RE = re.compile(r"-r[0-9]+(fix|reviewfix|cifix)\Z", re.IGNORECASE)
ROUND_FIX_RE = re.compile(r"-fix-r[0-9]+", re.IGNORECASE)
TOKEN_RE = re.compile(r"row_item_[A-Za-z0-9_]*")
WORD_RE = re.compile(r"[A-Za-z0-9_]+")
# row-item's label grammar (skills/_lib/ledger_import/locator.py LABEL_RE).
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}")

# The ITEMS grammar, ported from scripts/ledger-drift.py (ITEMS_LINE,
# ITEMS_ITEM_ID, CANDIDATE_ITEMS, _items_near_miss); a test pins the two.
ITEMS_ID_TOKEN = r"[A-Za-z0-9][A-Za-z0-9._-]*"
ITEMS_ITEM = rf"{ITEMS_ID_TOKEN}(?: \([^()]+\))?"
ITEMS_LINE = re.compile(rf"^ITEMS: ({ITEMS_ITEM}(?:, {ITEMS_ITEM})*)$")
ITEMS_ITEM_ID = re.compile(rf"({ITEMS_ID_TOKEN})(?: \([^()]+\))?")
CANDIDATE_ITEMS = re.compile(r"(?i)^(?:[-*>]\s*)?items\s*:")

READ_CHUNK = 65536
TERM_GRACE = 2.0
REAP_BOUND = 5.0
POLL = 0.05
MAX_TIMEOUT = 3600


class GrammarError(Exception):
    """One refusal name for the launcher."""


class UnsafeBrief(Exception):
    """The brief cannot be read through one checked descriptor."""


def read_brief(path: str) -> bytes:
    """Every byte of the brief, from the one descriptor this opens."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise UnsafeBrief(str(exc)) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UnsafeBrief("not a regular file")
        chunks = []
        while True:
            chunk = os.read(fd, READ_CHUNK)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError as exc:
        raise UnsafeBrief(str(exc)) from None
    finally:
        os.close(fd)


def opened_bodies(data: bytes) -> list[bytes]:
    """The text after ``ROWS:`` on every line that opens the grammar."""
    bodies = []
    for line in data.split(b"\n"):
        match = OPENER.match(line)
        if match:
            bodies.append(line[match.end():])
    return bodies


def check_id(value: str) -> None:
    if not ID_RE.fullmatch(value):
        raise GrammarError(ID_INVALID)
    if value[:3].lower() == "rm-":
        raise GrammarError(ID_INVALID)
    if ROUND_END_RE.search(value) or ROUND_FIX_RE.search(value):
        raise GrammarError(ID_INVALID)


def parse_body(raw: bytes) -> list[str]:
    """The ids of one opened line's body (the text after ``ROWS:``)."""
    try:
        rest = raw.decode("ascii")
    except UnicodeDecodeError:
        raise GrammarError(LINE_MALFORMED) from None
    if rest.strip() == "":
        raise GrammarError(LINE_EMPTY)
    if not rest.startswith(" ") or rest[1:2].isspace():
        raise GrammarError(LINE_SPACING)
    body = rest[1:]
    if "(" in body or ")" in body:
        raise GrammarError(LINE_STATUS)
    slots = body.split(",")
    if any(slot.strip() == "" for slot in slots):
        raise GrammarError(LINE_EMPTY_SLOT)
    ids = []
    for index, slot in enumerate(slots):
        if index:
            if not slot.startswith(" "):
                raise GrammarError(LINE_SPACING)
            slot = slot[1:]
        if any(ch.isspace() for ch in slot):
            raise GrammarError(LINE_SPACING)
        if not SLOT_RE.fullmatch(slot):
            raise GrammarError(LINE_MALFORMED)
        ids.append(slot)
    for value in ids:
        check_id(value)
    if len(set(ids)) != len(ids):
        raise GrammarError(ID_REPEATED)
    return ids


def parse(path: str, rows: str | None) -> list[str]:
    """The launch's ids: from ``--rows`` or the brief's one opened line."""
    bodies = opened_bodies(read_brief(path))
    if rows is not None:
        if bodies:
            raise GrammarError(CONFLICT)
        return parse_body(b" " + rows.encode("utf-8", "surrogateescape"))
    if not bodies:
        return []
    if len(bodies) > 1:
        raise GrammarError(DUPLICATE)
    return parse_body(bodies[0])


def _items_near_miss(raw: str) -> str | None:
    stripped = raw.strip()
    if not CANDIDATE_ITEMS.match(stripped):
        return None
    if raw != stripped and raw[:1] in " \t":
        return "items_line_indent"
    if re.match(r"^[-*>]", stripped):
        return "items_line_bullet"
    if not stripped.startswith("ITEMS:"):
        return "items_line_prefix"
    rest = stripped[len("ITEMS:"):]
    if rest == "":
        return "items_line_empty"
    if not rest.startswith(" ") or rest.startswith("  "):
        return "items_line_spacing"
    body = rest[1:]
    if body.endswith(",") or ",," in body or body.startswith(","):
        return "items_line_empty_slot"
    if ",  " in body or " ," in body:
        return "items_line_spacing"
    if body.count("(") != body.count(")") or ")" in body.split("(")[0]:
        return "items_line_parens"
    if "((" in body or "()" in body:
        return "items_line_parens"
    return "items_line_malformed"


def parse_items_line(line: str) -> list[str]:
    """One line under the ITEMS grammar: its ids, [] for prose, or GrammarError(reason)."""
    raw = line.rstrip("\n")
    match = ITEMS_LINE.fullmatch(raw)
    if match:
        return [item.group(1) for item in ITEMS_ITEM_ID.finditer(match.group(1))]
    reason = _items_near_miss(raw)
    if reason is None:
        return []
    raise GrammarError(reason)


def parse_items(path: str) -> list[str]:
    """The ids of every accepted ITEMS line in the brief, in order, each once."""
    text = read_brief(path).decode("utf-8", "surrogateescape")
    ids: list[str] = []
    for line in text.splitlines():
        for value in parse_items_line(line):
            if value not in ids:
                ids.append(value)
    return ids


def status_ok(verb: str, item_id: str, check: bool, line: str) -> bool:
    item = rf"(?:rm-)?{re.escape(item_id)}"
    head = rf"row-item {re.escape(verb)} {item}: "
    if check:
        tail = r"check (?:would-write=[0-9]+|no-op)"
    else:
        tail = r"(?:written=[0-9]+ revision=\S+|no-op revision=\S+)"
    return re.fullmatch(head + tail, line) is not None


def classify(verb: str, item_id: str, check: bool, rc: int | None, stdout: str,
             stderr: str, timed_out: str | None) -> tuple[bool, str]:
    """(success, item-or-token) under the success rule in the module docstring."""
    first = stdout.split("\n", 1)[0]
    stderr_token = None
    for line in stderr.splitlines():
        words = line.split()
        if words and words[0].startswith("row_item_"):
            stderr_token = TOKEN_RE.match(words[0]).group(0)
            break
    if (timed_out is None and rc == 0 and stderr_token is None
            and status_ok(verb, item_id, check, first)):
        return True, first.split(" ", 3)[2].rstrip(":")
    if stderr_token is not None:
        return False, stderr_token
    finding = re.fullmatch(rf"row-item {re.escape(verb)} \S+: finding (\S+)", first)
    if finding:
        word = WORD_RE.match(finding.group(1))
        if word:
            return False, word.group(0)
    if timed_out is not None:
        return False, timed_out
    return False, "unparsed"


def group_gone(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def stop_group(proc: subprocess.Popen, pgid: int) -> str:
    """Terminate, then kill, the helper's whole process group; reap and confirm."""
    # macOS answers EPERM when every process left in the group has ended and is
    # not yet reaped. Pass over it: group_gone alone decides how this ends.
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    deadline = time.monotonic() + TERM_GRACE
    while time.monotonic() < deadline:
        proc.poll()
        if group_gone(pgid):
            break
        time.sleep(POLL)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=REAP_BOUND)
    except subprocess.TimeoutExpired:
        pass
    deadline = time.monotonic() + REAP_BOUND
    while True:
        if group_gone(pgid):
            return "timeout"
        if time.monotonic() >= deadline:
            return "timeout_unreaped"
        time.sleep(POLL)


def held_by(stderr: str) -> str:
    """The holder a ``row_item_held`` refusal line names, else ``-``."""
    for line in stderr.splitlines():
        words = line.split()
        if words and words[0] == "row_item_held":
            if len(words) > 1 and LABEL_RE.fullmatch(words[1]):
                return words[1]
            return "-"
    return "-"


def run(timeout: int, helper: str, argv: list[str],
        detail: bool = False) -> tuple[bool, str, str]:
    """(success, rc text, item-or-token) for one bounded helper call."""
    verb, item_id = argv[0], argv[1]
    check = "--check" in argv[2:]
    try:
        proc = subprocess.Popen(
            [helper, *argv],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError:
        return False, "-", "unparsed"
    pgid = proc.pid
    timed_out = None
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = stop_group(proc, pgid)
        out, err = b"", b""
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()
    rc = None if timed_out is not None else proc.returncode
    err_text = err.decode("utf-8", "replace")
    ok, value = classify(verb, item_id, check, rc,
                         out.decode("utf-8", "replace"), err_text, timed_out)
    if detail and not ok and value == "row_item_held":
        value = f"{value} {held_by(err_text)}"
    return ok, "-" if rc is None else str(rc), value


def usage(message: str) -> int:
    sys.stderr.write(f"launch_rows: usage: {message}\n")
    return EXIT_USAGE


def main_parse(args: list[str]) -> int:
    if not args:
        return usage("parse <brief> [--rows <value>] [--grammar rows|items]")
    path, rest = args[0], args[1:]
    rows = None
    grammar = None
    while rest:
        if rest[0] == "--rows" and len(rest) >= 2 and rows is None:
            rows, rest = rest[1], rest[2:]
        elif rest[0] == "--grammar" and len(rest) >= 2 and grammar is None \
                and rest[1] in ("rows", "items"):
            grammar, rest = rest[1], rest[2:]
        else:
            return usage(f"unexpected argument {rest[0]!r}")
    if grammar == "items" and rows is not None:
        return usage("--rows is not taken with --grammar items")
    try:
        ids = parse_items(path) if grammar == "items" else parse(path, rows)
    except UnsafeBrief:
        sys.stderr.write(BRIEF_UNSAFE + "\n")
        return EXIT_UNSAFE
    except GrammarError as refusal:
        name = f"launch_seat_{refusal}" if grammar == "items" else f"{refusal}"
        sys.stderr.write(f"{name}\n")
        return EXIT_GRAMMAR
    sys.stdout.write("".join(f"{value}\n" for value in ids))
    return EXIT_OK


def main_run(args: list[str]) -> int:
    timeout = helper = None
    detail = False
    while args and args[0] != "--":
        if args[0] == "--detail" and not detail:
            detail, args = True, args[1:]
        elif args[0] == "--timeout" and len(args) >= 2 and timeout is None:
            if not re.fullmatch(r"[1-9][0-9]{0,3}", args[1]) or int(args[1]) > MAX_TIMEOUT:
                return usage("--timeout takes whole seconds from 1 to 3600")
            timeout, args = int(args[1]), args[2:]
        elif args[0] == "--helper" and len(args) >= 2 and helper is None:
            helper, args = args[1], args[2:]
        else:
            return usage(f"unexpected argument {args[0]!r}")
    if timeout is None or helper is None or not args or len(args) < 3:
        return usage("run [--detail] --timeout <s> --helper <path> -- <verb> <ID> [args...]")
    ok, rc, value = run(timeout, helper, args[1:], detail)
    sys.stdout.write(f"{'ok' if ok else 'fail'} {rc} {value}\n")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["parse"]:
        return main_parse(args[1:])
    if args[:1] == ["run"]:
        return main_run(args[1:])
    return usage("launch_rows.py parse|run ...")


if __name__ == "__main__":
    raise SystemExit(main())
