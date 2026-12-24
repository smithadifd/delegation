#!/usr/bin/env python3
"""Resolve which seat should receive a `packet final` message.

A seat at WRAP launches its successor and keeps draining. By the time it sends
`packet final`, that successor may already have rolled to a successor of its
own, so the name the sender launched can point at a seat that is no longer
taking hand-offs. This helper follows the successor chain the launcher
recorded in the wave scratch and prints the label of the seat at the end of
it: the name to send `packet final` to.

Where the chain comes from
--------------------------
`launch-seat.sh` writes two ledgers into the wave scratch:

* `launch-ledger.tsv` (11 or 12 columns): one row per launch outcome —
  timestamp, kind, harness, model, effort, cwd, brief, workspace, pid,
  status, shared-clone reason, wrap override. A continuation seat is launched
  with `--kind continuation` and `--brief <scratch>/handoff-<predecessor>.txt`
  (the predecessor's packet), so a `continuation` row with status `launched`
  records "this launch continues <predecessor>".
* `seat-lifecycle.tsv` (13 columns): one `launch` row per seat carrying its
  label plus the same identity (harness, cwd, workspace, pid), and `watch`
  rows carrying the seat's watcher scratch.

A link predecessor -> successor is a `continuation` row whose brief resolves
(realpath) to exactly `<scratch>/handoff-<predecessor>.txt` in this wave
scratch, joined to the one lifecycle `launch` row with the same (harness,
cwd, workspace, pid) identity, which names the successor. That is the same
identity join the launcher's own `effective_lifecycle_rows` uses, and a
launch whose final ledger status is `watch_unarmed`, `transcript_missing` or
`launch_refused` is not a seat, exactly as the launcher treats it.

A seat is a chain node only when both halves of that join exist: a
lifecycle `launch` row with no `launched` launch-ledger row refuses. A
continuation whose brief is named `handoff-<seat>.txt` but lives in another
directory is never a link: the walk refuses when it reaches that seat. One
naming a label this wave never launched is unrelated; the walk only visits
seats of this wave, so it never reaches it.

`ack` rows are not chain links: they record which seat accepted a hand-off,
and with this helper a hand-off can be accepted by a seat further down the
chain, so counting them as links would manufacture forks.

What "live" means
-----------------
The live seat is the tail: the seat with no recorded successor. A tail that
has already finished or handed off is not live, and the helper refuses
rather than send to it: a `done.txt` or `retired-<label>.txt` in any watcher
scratch recorded for it, or an `ack` row naming it as the predecessor.

Refusals
--------
Any ambiguity refuses with a named error on stderr that lists the candidate
seat labels, and exits 1. Nothing is guessed: labels match exactly, never by
prefix or lineage. A ledger that is missing, a symlink, or malformed exits 2.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PACKET_BRIEF_RE = re.compile(r"^handoff-(.+)\.txt$")
FAILED_LAUNCH_STATUSES = frozenset({"watch_unarmed", "transcript_missing", "launch_refused"})
LIFECYCLE_EVENTS = frozenset(
    {"launch", "watch", "watch-bypass", "watch-unarmed", "ack", "quit-sent", "quit-refused"}
)
WATCH_EVENTS = frozenset({"watch", "watch-bypass", "watch-unarmed"})

EXIT_REFUSED = 1
EXIT_UNVERIFIABLE = 2


class Refusal(Exception):
    """The chain cannot name exactly one live seat."""

    def __init__(self, reason: str, detail: str, candidates: list[str]) -> None:
        self.reason = reason
        self.detail = detail
        self.candidates = candidates
        super().__init__(self.message())

    def message(self) -> str:
        names = ", ".join(self.candidates) if self.candidates else "none"
        return f"packet_final_target_{self.reason}: {self.detail} (candidate seats: {names})"


class Unverifiable(Exception):
    """A ledger could not be read as the launcher writes it."""


@dataclass
class Chain:
    seats: dict[str, int] = field(default_factory=dict)
    successors: dict[str, list[str]] = field(default_factory=dict)
    broken: dict[str, list[str]] = field(default_factory=dict)
    foreign: dict[str, list[str]] = field(default_factory=dict)
    unjoined: set[str] = field(default_factory=set)
    watch_dirs: dict[str, list[str]] = field(default_factory=dict)
    acked: dict[str, list[str]] = field(default_factory=dict)


def _read_rows(path: Path, widths: tuple[int, ...]) -> list[list[str]]:
    if path.is_symlink() or not path.is_file():
        raise Unverifiable(f"packet_final_target_ledger_unreadable: {path}")
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line:
            continue
        fields = line.split("\t")
        if len(fields) not in widths:
            raise Unverifiable(
                f"packet_final_target_ledger_malformed: {path}:{number} has "
                f"{len(fields)} columns"
            )
        rows.append(fields)
    return rows


def load_chain(scratch: Path) -> Chain:
    ledger = _read_rows(scratch / "launch-ledger.tsv", (11, 12))
    lifecycle = _read_rows(scratch / "seat-lifecycle.tsv", (13,))

    for number, row in enumerate(lifecycle, 1):
        if row[1] not in LIFECYCLE_EVENTS:
            raise Unverifiable(
                f"packet_final_target_ledger_malformed: seat-lifecycle.tsv row "
                f"{number} has unknown event {row[1]!r}"
            )

    # Last ledger status per launch identity (harness, cwd, workspace, pid).
    final_status: dict[tuple[str, str, str, str], str] = {}
    for row in ledger:
        final_status[(row[2], row[5], row[7], row[8])] = row[9]

    launches_by_identity: dict[tuple[str, str, str, str], list[str]] = {}
    for row in lifecycle:
        if row[1] == "launch":
            launches_by_identity.setdefault((row[3], row[4], row[5], row[7]), []).append(row[2])

    launched = {(row[2], row[5], row[7], row[8]) for row in ledger if row[9] == "launched"}

    chain = Chain()
    for identity, labels in launches_by_identity.items():
        if len(labels) == 1 and final_status.get(identity) in FAILED_LAUNCH_STATUSES:
            continue
        for label in labels:
            chain.seats[label] = chain.seats.get(label, 0) + 1
            if identity not in launched:
                chain.unjoined.add(label)

    for row in lifecycle:
        if row[1] in WATCH_EVENTS and row[8] not in ("", "-"):
            chain.watch_dirs.setdefault(row[2], []).append(row[8])
        elif row[1] == "ack":
            chain.acked.setdefault(row[2], []).append(row[10])

    for row in ledger:
        if row[1] != "continuation" or row[9] != "launched":
            continue
        match = PACKET_BRIEF_RE.match(Path(row[6]).name)
        if not match:
            continue
        predecessor = match.group(1)
        identity = (row[2], row[5], row[7], row[8])
        # Only a launch that actually started can link or refuse as foreign.
        if final_status.get(identity) in FAILED_LAUNCH_STATUSES:
            continue
        packet = os.path.realpath(scratch / f"handoff-{predecessor}.txt")
        if os.path.realpath(row[6]) != packet:
            chain.foreign.setdefault(predecessor, []).append(row[6])
            continue
        labels = launches_by_identity.get(identity, [])
        if len(labels) != 1:
            described = (
                f"no seat launch row for {row[7]} pid {row[8]} at {row[5]}"
                if not labels
                else f"{len(labels)} seat launch rows share {row[7]} pid {row[8]}"
            )
            chain.broken.setdefault(predecessor, []).append(described)
            continue
        successors = chain.successors.setdefault(predecessor, [])
        if labels[0] not in successors:
            successors.append(labels[0])
    return chain


def _check_seat(chain: Chain, label: str) -> None:
    count = chain.seats.get(label, 0)
    if count > 1:
        raise Refusal("seat_reused", f"{label} has {count} launch rows", [label])
    if label in chain.unjoined:
        raise Refusal(
            "unjoined_seat",
            f"{label} has a seat-lifecycle launch row but no launched launch-ledger row",
            [label],
        )


def resolve(chain: Chain, addressed: str) -> str:
    if not LABEL_RE.match(addressed) or chain.seats.get(addressed, 0) == 0:
        raise Refusal(
            "unknown_seat",
            f"{addressed!r} has no launch row in this scratch",
            sorted(chain.seats),
        )
    _check_seat(chain, addressed)

    path = [addressed]
    current = addressed
    # Each step adds a new seat to the path, so a walk longer than the seat
    # count can only be a loop; the bound keeps a regression from spinning.
    for _ in range(len(chain.seats) + 1):
        if current in chain.foreign:
            raise Refusal(
                "foreign_brief",
                f"a launch continues {current} from a packet outside this scratch: "
                + "; ".join(chain.foreign[current]),
                path + chain.successors.get(current, []),
            )
        if current in chain.broken:
            raise Refusal(
                "broken_link",
                f"{current} has a recorded successor missing from the ledger: "
                + "; ".join(chain.broken[current]),
                path + chain.successors.get(current, []),
            )
        successors = chain.successors.get(current, [])
        if len(successors) > 1:
            raise Refusal(
                "fork",
                f"{current} has {len(successors)} recorded successors",
                list(successors),
            )
        if not successors:
            break
        nxt = successors[0]
        if nxt in path:
            raise Refusal(
                "cycle",
                "the successor chain loops: " + " -> ".join(path + [nxt]),
                list(path),
            )
        _check_seat(chain, nxt)
        path.append(nxt)
        current = nxt
    else:
        raise Refusal(
            "cycle",
            f"the successor walk passed {len(chain.seats)} seats without ending",
            list(path),
        )

    tail = current
    if chain.acked.get(tail):
        raise Refusal(
            "tail_handed_off",
            f"{tail} already handed off to " + ", ".join(chain.acked[tail]),
            path + chain.acked[tail],
        )
    for watch_dir in chain.watch_dirs.get(tail, []):
        for receipt in ("done.txt", f"retired-{tail}.txt"):
            candidate = Path(watch_dir) / receipt
            if candidate.is_file() or candidate.is_symlink():
                raise Refusal(
                    "tail_retired",
                    f"{tail} has {candidate} and no recorded successor",
                    list(path),
                )
    return tail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print the live seat at the end of the recorded successor chain."
    )
    parser.add_argument("--scratch", type=Path, required=True,
                        help="Wave scratch holding launch-ledger.tsv and seat-lifecycle.tsv")
    parser.add_argument("--seat", required=True,
                        help="Seat label the packet final is addressed to (the successor you launched)")
    args = parser.parse_args(argv)
    try:
        tail = resolve(load_chain(args.scratch), args.seat)
    except Unverifiable as err:
        print(str(err), file=sys.stderr)
        return EXIT_UNVERIFIABLE
    except Refusal as err:
        print(err.message(), file=sys.stderr)
        return EXIT_REFUSED
    print(tail)
    return 0


if __name__ == "__main__":
    sys.exit(main())
