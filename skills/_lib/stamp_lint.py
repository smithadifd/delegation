"""Check ledger stamps in Markdown blocks for backwards time.

Blank lines, unstamped headings, and code fences separate blocks. Explicit EDT and
EST use UTC-4 and UTC-5; dated ET uses New York's offset for that date. Z is UTC.
Undated Eastern stamps compare by clock time, including mixed ET/EDT/EST pairs.
Unzoned stamps compare only with other unzoned stamps. Incomparable adjacent
stamps are not flagged. An explicit "stamp:" label selects the time after it;
otherwise the first time on the line is the stamp.
"""

import argparse
from datetime import date, datetime
from pathlib import Path
import re
from zoneinfo import ZoneInfo


STAMP = re.compile(
    r"(?<![\d:])(?:(?P<day>\d{4}-\d{2}-\d{2})[ T])?"
    r"(?P<hour>[01]\d|2[0-3]):(?P<minute>[0-5]\d)"
    r"(?:[ \t]*(?P<zone>EDT|EST|ET|Z))?(?![A-Za-z\d:])"
)
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
STAMP_LABEL = re.compile(r"\bstamp\s*:\s*", re.IGNORECASE)
OFFSETS = {"Z": 0, "EDT": -4 * 60, "EST": -5 * 60}


def backwards_stamps(text: str) -> list[str]:
    """Return line-numbered regressions and invalid dates."""
    errors = []
    previous = None
    current_day = None
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        marker = FENCE.match(line)
        if marker:
            if fence is None:
                fence = marker.group(1)[0]
            elif marker.group(1)[0] == fence:
                fence = None
            previous = None
            current_day = None
            continue
        if fence is not None or not line.strip():
            if fence is None:
                previous = None
                current_day = None
            continue
        label = STAMP_LABEL.search(line)
        if label:
            match = STAMP.search(line, label.end())
        else:
            match = STAMP.search(line)
        if line.lstrip().startswith("#"):
            previous = None
            current_day = None
        if not match:
            continue
        if match.group("day"):
            try:
                current_day = date.fromisoformat(match.group("day"))
            except ValueError:
                errors.append(f"line {number}: invalid stamp date {match.group('day')}")
                previous = None
                current_day = None
                continue
        day = current_day or date.min
        minute = int(match.group("hour")) * 60 + int(match.group("minute"))
        zone = match.group("zone")
        if zone in OFFSETS:
            offset = OFFSETS[zone]
            group = "utc"
        elif zone == "ET" and current_day:
            local = datetime.combine(day, datetime.min.time()).replace(
                hour=int(match.group("hour")), minute=int(match.group("minute")),
                tzinfo=ZoneInfo("America/New_York"),
            )
            offset = int(local.utcoffset().total_seconds() // 60)
            group = "utc"
        else:
            offset = 0
            group = zone or "un zoned"
        stamp = day.toordinal() * 1440 + minute - offset
        eastern = zone in ("ET", "EDT", "EST") and current_day is None
        comparable = False
        if previous is not None:
            if eastern and previous[2]:
                comparable = minute < previous[3]
            elif group == previous[1]:
                comparable = stamp < previous[0]
        if comparable:
            errors.append(
                f"line {number}: stamp {match.group(0)} is earlier than previous stamp"
            )
        previous = (stamp, group, eastern, minute)
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    errors = []
    for path in args.paths:
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"{path}: {exc.strerror or exc}")
            return 2
        errors.extend(f"{path}: {error}" for error in backwards_stamps(content))
    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
