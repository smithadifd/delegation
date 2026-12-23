#!/usr/bin/env python3
"""Next-wave offer — one informational line at the close when the queue is in its tail.

Rule (owner election 2026-10-24): the close prints a next-wave offer whenever
the ready queue is under the measured thresholds. The thresholds are the
provisional operating thresholds of foundry `topics/queue-tail-thresholds-2026-10-03.md`
(§ Two threshold proposals, § Part B boundary). The offer prints only when ALL hold:

  1. `ready_rows == 0`          no row whose preconditions are met and whose first
                               builder has not started;
  2. `builds_outstanding <= 1` rows whose builder has started and are not yet
                               terminal (merged, parked, closed or done), a fix
                               round and a row in review included;
  3. at least 6 latent AI-able-now items, when the count is available (the
     inherited latent-supply rule; `None` means "not counted" and the rule is
     not evaluated, the line says so);
  4. no pool that binds the next wave is in TIGHT or EXHAUSTED state.

The offer is informational: one line, printed once. It never asks a question and
never launches anything. Exit status is 0 whether or not a line prints.

    python3 next_wave_offer.py --ready N --outstanding N [--latent N] [--meter-file F]

`--ready` and `--outstanding` are required. A call without both prints one stderr
line and no offer, and exits 2 (the close leaves the line out and carries on).

`--meter-file` is a saved copy of `meter_board.py`'s own output. Pool state is
read from its exact strings and is never recomputed here:

  * `Posture (meter board): <LEAN|NORMAL|UNAVAILABLE> — …` is the posture line;
  * a line carrying `TIGHT-RUNWAY` (meter_board's `TIGHT-RUNWAY HEADS-UP: …`) or
    the word `TIGHT` marks a tight pool;
  * a line carrying the word `EXHAUSTED` marks an exhausted pool (meter_board
    emits no such string today; the marker is the one SP5 names).

EXHAUSTED outranks TIGHT, which outranks the posture. Only TIGHT and EXHAUSTED
withhold the offer; LEAN, NORMAL, UNAVAILABLE and "not read" (no posture line)
are printed in the line as they are.

Where the counts come from: the close's own reconcile. Step 4 of session-handoff
passes the ready-row count and the builds-outstanding count it already prints in
the road-ahead, plus the latent count when it has one. This script does not read
the wave SoT or guess when a row is finished: the SoT carries no reliable
lifecycle signal for that. A later row counts both numbers from the ledger's
`item.phase` view (EO55) and feeds them to this same CLI.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Iterable, Optional

LATENT_MIN = 6
MAX_OUTSTANDING = 1
BLOCKING_STATES = ("TIGHT", "EXHAUSTED")
NOT_READ = "not read"

POSTURE_RE = re.compile(r"^Posture \(meter board\): (LEAN|NORMAL|UNAVAILABLE)\b")
_EXHAUSTED_RE = re.compile(r"\bEXHAUSTED\b")
_TIGHT_RE = re.compile(r"\bTIGHT(?:-RUNWAY)?\b")


# ---------------------------------------------------------------- the offer


def pool_state(pool_lines: Iterable[str] | str) -> str:
    """Name the pool state from meter_board's own output lines.

    EXHAUSTED, then TIGHT, then the posture word; `not read` when none appears.
    """
    lines = pool_lines.splitlines() if isinstance(pool_lines, str) else list(pool_lines)
    if any(_EXHAUSTED_RE.search(line) for line in lines):
        return "EXHAUSTED"
    if any(_TIGHT_RE.search(line) for line in lines):
        return "TIGHT"
    for line in lines:
        match = POSTURE_RE.match(line.strip())
        if match:
            return match.group(1)
    return NOT_READ


def _count(name: str, value: object, *, optional: bool = False) -> Optional[int]:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer, got {value!r}")
    return value


def offer_line(
    ready_rows: int,
    builds_outstanding: int,
    latent_ai_able: Optional[int],
    pool_lines: Iterable[str] | str = (),
) -> Optional[str]:
    """Return the one offer line, or None when any threshold is not met."""
    ready = _count("ready_rows", ready_rows)
    outstanding = _count("builds_outstanding", builds_outstanding)
    latent = _count("latent_ai_able", latent_ai_able, optional=True)
    state = pool_state(pool_lines)

    if ready != 0:
        return None
    if outstanding > MAX_OUTSTANDING:
        return None
    if latent is not None and latent < LATENT_MIN:
        return None
    if state in BLOCKING_STATES:
        return None

    builds = f"{outstanding} build{'' if outstanding == 1 else 's'} outstanding"
    supply = (
        "latent AI-able supply not counted"
        if latent is None
        else f"{latent} latent AI-able item{'' if latent == 1 else 's'}"
    )
    return (
        f"Next wave: the queue is in its tail ({ready} ready, {builds}, {supply}, "
        f"pools {state}); a CHART seat can chart the next wave."
    )


# ---------------------------------------------------------------------- CLI


def _nonneg(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0: {text!r}")
    return value


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--ready", type=_nonneg, help="ready rows (first builder not started)")
    parser.add_argument("--outstanding", type=_nonneg, help="rows with an active builder")
    parser.add_argument("--latent", type=_nonneg, default=None, help="latent AI-able-now items; omit when not counted")
    parser.add_argument("--meter-file", type=Path, help="saved meter_board.py output")
    args = parser.parse_args(argv)

    if args.ready is None or args.outstanding is None:
        print("next_wave_offer: no offer, --ready and --outstanding are required "
              "(the counts come from the close's own reconcile)", file=sys.stderr)
        return 2

    try:
        meter = args.meter_file.read_text(encoding="utf-8") if args.meter_file else ""
    except (OSError, UnicodeError, ValueError) as exc:
        print("next_wave_offer: " + str(exc).replace("\n", " "), file=sys.stderr)
        return 2

    line = offer_line(args.ready, args.outstanding, args.latent, meter)
    if line:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
