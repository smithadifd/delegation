#!/usr/bin/env python3
"""seat_holder: the dispatching seat's row holder, from launcher-pinned state only.

The one resolver for every toolkit caller that claims a row for a seat.
``scripts/roll-dispatch.sh`` runs this file and ``scripts/loop_adapter.py``
imports it, so the two cannot answer differently for one pinned state.

    python3 -I seat_holder.py SEAT REGISTRY GIVEN

SEAT is ``CLEANUP_SEAT`` (the seat's name, set by scripts/launch-seat.sh),
REGISTRY is ``CLEANUP_ITEMS_REGISTRY``, and GIVEN is the seat name the caller
was handed (``--seat``), each the empty string when unset. The holder is
``<seat>@<session>``: the session of the seat's latest ``watch`` row after its
latest ``launch`` row in ``L/seat-lifecycle.tsv``, where REGISTRY must be
exactly ``L/watch-<SEAT>/cleanup-items.tsv``. A pinned seat whose lifecycle has
no such ``watch`` row (launched ``--no-watch``) answers its bare name. GIVEN
names the holder only when nothing is pinned (both SEAT and REGISTRY empty).

Answers, one stdout line and the exit code:

    0  HOLDER AGENT NAME_ONLY   the holder, the seat's bare name, and 1 when
                                the holder is the bare name of a pinned seat
                                with no watch row, else 0
    3  PINNED GIVEN             a pinned seat and a different given name
    4  (empty line)             nothing pinned and nothing given
    5  SEAT REASON              a pin that does not read: one of the two
                                variables alone (pin_incomplete), a seat name
                                outside the grammar (seat_name_invalid), a
                                registry path that is not the canonical one
                                (registry_not_canonical), a lifecycle file that
                                is not a regular UTF-8 file
                                (lifecycle_unreadable, lifecycle_malformed), a
                                malformed row of the seat (lifecycle_malformed),
                                or no ``launch`` row of the seat
                                (launch_row_missing)

Nothing here reads LEDGER_AGENT, the ledger actor, an item or any other
variable: an unresolved holder never falls back to a name from anywhere else.
"""

from __future__ import annotations

import os
import re
import stat
import sys

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def resolve(seat: str, registry: str, given: str) -> tuple[int, tuple[str, ...]]:
    """The answer for one pinned state: (exit code, the words of the stdout line)."""
    if not seat and not registry:
        if given:
            return 0, (given, given, "0")
        return 4, ()
    if not seat or not registry:
        return 5, (seat or "-", "pin_incomplete")
    if not NAME.fullmatch(seat):
        return 5, ("-", "seat_name_invalid")
    if given and given != seat:
        return 3, (seat, given)
    if (not os.path.isabs(registry) or os.path.basename(registry) != "cleanup-items.tsv"
            or os.path.basename(os.path.dirname(registry)) != "watch-" + seat):
        return 5, (seat, "registry_not_canonical")
    lifecycle = os.path.join(os.path.dirname(os.path.dirname(registry)), "seat-lifecycle.tsv")
    try:
        fd = os.open(lifecycle, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return 5, (seat, "lifecycle_unreadable")
    chunks = []
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return 5, (seat, "lifecycle_unreadable")
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    except OSError:
        return 5, (seat, "lifecycle_unreadable")
    finally:
        os.close(fd)
    try:
        text = b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        return 5, (seat, "lifecycle_malformed")
    launched, session = False, None
    for line in text.split("\n"):
        if not line:
            continue
        fields = line.split("\t")
        if len(fields) < 3:
            return 5, (seat, "lifecycle_malformed")
        if fields[2] != seat:
            continue
        if fields[1] == "launch":
            launched, session = True, None
        elif fields[1] == "watch":
            if len(fields) < 7 or not UUID.fullmatch(fields[6]):
                return 5, (seat, "lifecycle_malformed")
            if launched:
                session = fields[6]
    if not launched:
        return 5, (seat, "launch_row_missing")
    if session is None:
        return 0, (seat, seat, "1")
    return 0, (seat + "@" + session, seat, "0")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        sys.stderr.write("usage: seat_holder.py SEAT REGISTRY GIVEN\n")
        return 2
    code, words = resolve(*argv)
    sys.stdout.write(" ".join(words) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
