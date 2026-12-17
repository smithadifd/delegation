"""Lane picks: the record each lane launch writes, and the defect rule over it.

``scripts/lane-launch.sh`` prints one line per launch and appends one JSON
record per launch to ``lane-picks.jsonl`` in the lane scratch. The record
carries what was true at the pick: the model, the job, the quota reading of
the picked pool and of every pool a burn note named, and the guidance in
force with the models the job's fit table qualifies in each burned pool.

``find_defects`` reads those records back. A pick is a defect when it was made
on a pool other than the one a burn note named, while that pool still had quota
in the recorded reading and the fit table qualified a model there for the same
job. A protect note, a burn on a pool with no quota left, a burn on a pool with
no qualified model, a reading that is unavailable and a pick with no work kind
are never defects: guidance is honoured inside the standard, never over it, so
it never makes an unqualified model eligible.

Every live launch also appends one line to ``lane-launches.tsv`` before it
asks for a pick record, as five tab-separated fields: launch token, id, kind,
round, model. The
launch token is repeated in the pick record. ``check_scratch`` fails by name
for any launch line that has no pick record, so a record that could not be
written, or a helper that could not run, is never read as a clean log.

Pure standard library. Reading a log that cannot be parsed, or a record that
does not hold every documented field with its type and invariants, raises
``PickLogError`` naming the file and line; it is never treated as clean.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable

SCHEMA = "lane-pick/v1"
PICKS_FILENAME = "lane-picks.jsonl"
LAUNCHES_FILENAME = "lane-launches.tsv"
READING_OK = "ok"
UNAVAILABLE = "UNAVAILABLE"
SOURCES = ("work-kind", "caller-pinned")
DIRECTIONS = ("burn", "protect")
# A window with one of these statuses was read; anything else is UNAVAILABLE.
READ_WINDOW_STATUSES = ("healthy", "tight")
WINDOW_STATUSES = READ_WINDOW_STATUSES + (UNAVAILABLE,)
KINDS = ("build", "review", "blind")
LINE_PREFIX = "LANE_PICK="
_STAMP_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


class PickLogError(ValueError):
    """A picks log that cannot be read as a list of valid records."""


@dataclass(frozen=True)
class Defect:
    record: dict[str, Any]
    item: dict[str, Any]
    reading: dict[str, Any]

    def describe(self) -> str:
        rec, item = self.record, self.item
        pool = rec["pool"] or "unknown pool"
        qualified = ", ".join(item["qualified_models"])
        return (
            f"DEFECT: pick {rec['id']} {rec['kind']} r{rec['round']} at {rec['at']} "
            f"used {rec['model']} ({pool}) against guidance {item['item_id']} "
            f"(burn {item['pool']}, {item['starts']} to {item['expires']}: "
            f"{item['reason']}): {item['pool']} had quota left "
            f"({reading_text(self.reading)}) and {qualified} "
            f"qualified for work kind {rec['work_kind']}"
        )


def window_percent(window: dict[str, Any]) -> float | None:
    value = window.get("remaining_percent")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def reading_text(reading: dict[str, Any]) -> str:
    """One short phrase for a recorded pool reading."""
    parts = []
    for window in reading["windows"]:
        if window["status"] in READ_WINDOW_STATUSES:
            parts.append(f"{window['label']} {window_percent(window):.1f}% left ({window['status']})")
    if parts:
        return ", ".join(parts)
    detail = reading.get("detail") or "no window could be read"
    return f"{UNAVAILABLE}: {detail}"


def quota_left(reading: dict[str, Any]) -> bool | None:
    """True when every readable window has quota, False when one has none.

    ``None`` when the reading is unavailable: quota is then unknown, and an
    unknown reading never supports a defect.
    """
    if reading["status"] != READING_OK:
        return None
    windows = [w for w in reading["windows"] if w["status"] in READ_WINDOW_STATUSES]
    if not windows:
        return None
    return all(window_percent(w) > 0 for w in windows)


def _fail(where: str, problem: str) -> PickLogError:
    return PickLogError(f"{where}: {problem}")


def _require(record: dict[str, Any], key: str, kinds: tuple[type, ...], where: str) -> Any:
    if key not in record:
        raise _fail(where, f"missing field {key!r}")
    value = record[key]
    if isinstance(value, bool) or not isinstance(value, kinds):
        names = "/".join("null" if k is type(None) else k.__name__ for k in kinds)
        raise _fail(where, f"field {key!r} must be {names}")
    return value


def _nonblank(record: dict[str, Any], key: str, where: str) -> str:
    value = _require(record, key, (str,), where)
    if not value.strip():
        raise _fail(where, f"field {key!r} must not be blank")
    return value


def _iso_date(record: dict[str, Any], key: str, where: str) -> None:
    value = _nonblank(record, key, where)
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        parsed = None
    if parsed is None or parsed.isoformat() != value:
        raise _fail(where, f"field {key!r} must be an ISO date (YYYY-MM-DD)")


def _validate_window(window: Any, where: str) -> bool:
    """Check one window; True when it holds a reading."""
    if not isinstance(window, dict):
        raise _fail(where, "a window is not a JSON object")
    _nonblank(window, "label", where)
    status = _require(window, "status", (str,), where)
    if status not in WINDOW_STATUSES:
        raise _fail(where, f"field 'status' must be one of {list(WINDOW_STATUSES)}")
    detail = _require(window, "detail", (str, type(None)), where)
    percent = _require(window, "remaining_percent", (int, float, type(None)), where)
    if status in READ_WINDOW_STATUSES:
        if percent is None:
            raise _fail(where, f"status {status!r} needs a numeric 'remaining_percent'")
        if not 0 <= percent <= 100:
            raise _fail(where, "field 'remaining_percent' must be between 0 and 100")
        return True
    if percent is not None:
        raise _fail(where, f"status {UNAVAILABLE!r} must not carry 'remaining_percent'")
    if detail is None or not detail.strip():
        raise _fail(where, f"status {UNAVAILABLE!r} needs a 'detail'")
    return False


def _validate_reading(pool: str, reading: Any, where: str) -> None:
    spot = f"{where}: readings[{pool!r}]"
    if not isinstance(reading, dict):
        raise _fail(spot, "reading is not a JSON object")
    status = _require(reading, "status", (str,), spot)
    if status not in (READING_OK, UNAVAILABLE):
        raise _fail(spot, f"field 'status' must be {READING_OK!r} or {UNAVAILABLE!r}")
    detail = _require(reading, "detail", (str, type(None)), spot)
    windows = _require(reading, "windows", (list,), spot)
    readable = sum(_validate_window(w, f"{spot} window {i}") for i, w in enumerate(windows))
    if status == READING_OK and not readable:
        raise _fail(spot, f"status {READING_OK!r} needs at least one readable window")
    if status == UNAVAILABLE:
        if readable:
            raise _fail(spot, f"status {UNAVAILABLE!r} must not hold a readable window")
        if detail is None or not detail.strip():
            raise _fail(spot, f"status {UNAVAILABLE!r} needs a 'detail'")


def _validate_guidance(guidance: Any, where: str) -> list[dict[str, Any]]:
    spot = f"{where}: guidance"
    if not isinstance(guidance, dict):
        raise _fail(spot, "guidance is not a JSON object")
    status = _require(guidance, "status", (str,), spot)
    if status not in (READING_OK, UNAVAILABLE):
        raise _fail(spot, f"field 'status' must be {READING_OK!r} or {UNAVAILABLE!r}")
    detail = _require(guidance, "detail", (str, type(None)), spot)
    items = _require(guidance, "items", (list,), spot)
    if status == UNAVAILABLE:
        if detail is None or not detail.strip():
            raise _fail(spot, f"status {UNAVAILABLE!r} needs a 'detail'")
        if items:
            raise _fail(spot, f"status {UNAVAILABLE!r} must not list items")
    for index, item in enumerate(items):
        where_item = f"{spot} item {index}"
        if not isinstance(item, dict):
            raise _fail(where_item, "an item is not a JSON object")
        for key in ("item_id", "pool", "reason"):
            _nonblank(item, key, where_item)
        _iso_date(item, "starts", where_item)
        _iso_date(item, "expires", where_item)
        direction = _require(item, "direction", (str,), where_item)
        if direction not in DIRECTIONS:
            raise _fail(where_item, f"field 'direction' must be one of {list(DIRECTIONS)}")
        qualified = _require(item, "qualified_models", (list, type(None)), where_item)
        if qualified is not None and not all(isinstance(m, str) and m for m in qualified):
            raise _fail(where_item, "field 'qualified_models' must hold model ids")
        if direction != "burn" and qualified is not None:
            raise _fail(where_item, "only a burn item carries 'qualified_models'")
    return items


def validate_record(record: Any, where: str) -> dict[str, Any]:
    """Return ``record`` when it holds every documented field, else raise.

    Each field is required with its type; windows and readings obey their
    status invariants (a read window has a number from 0 to 100, an unavailable
    one has a detail and no number); the picked pool and every burned pool have
    a reading. A record that fails any of this never becomes "unknown": it is an
    error that names the field.
    """
    if not isinstance(record, dict):
        raise _fail(where, "record is not a JSON object")
    if record.get("schema") != SCHEMA:
        raise _fail(where, f"field 'schema' must be {SCHEMA!r}")
    if not _STAMP_RE.match(_require(record, "at", (str,), where)):
        raise _fail(where, "field 'at' must be a UTC time (YYYY-MM-DDTHH:MM:SSZ)")
    for key in ("id", "round", "model"):
        _nonblank(record, key, where)
    if _require(record, "kind", (str,), where) not in KINDS:
        raise _fail(where, f"field 'kind' must be one of {list(KINDS)}")
    _require(record, "work_kind", (str, type(None)), where)
    pool = _require(record, "pool", (str, type(None)), where)
    _require(record, "launch", (str, type(None)), where)
    if _require(record, "source", (str,), where) not in SOURCES:
        raise _fail(where, f"field 'source' must be one of {list(SOURCES)}")
    if not _nonblank(record, "line", where).startswith(LINE_PREFIX):
        raise _fail(where, f"field 'line' must start with {LINE_PREFIX!r}")
    readings = _require(record, "readings", (dict,), where)
    for name, reading in readings.items():
        _validate_reading(name, reading, where)
    items = _validate_guidance(_require(record, "guidance", (dict,), where), where)
    needed = ([pool] if pool is not None else []) + [i["pool"] for i in items if i["direction"] == "burn"]
    for name in needed:
        if name not in readings:
            raise _fail(where, f"no reading recorded for pool {name!r}")
    return record


def read_picks(path: Path) -> list[dict[str, Any]]:
    """Every record in one picks log, or ``PickLogError`` naming file and line."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PickLogError(f"{path}: cannot be read ({exc})") from exc
    records = []
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        where = f"{path}:{number}"
        try:
            parsed = json.loads(line)
        except ValueError as exc:
            raise _fail(where, f"line is not valid JSON ({exc})") from exc
        records.append(validate_record(parsed, where))
    return records


def find_defects(records: Iterable[dict[str, Any]]) -> list[Defect]:
    """Each (pick, burn note) pair that breaks the rule in the module docstring."""
    defects: list[Defect] = []
    for record in records:
        guidance = record["guidance"]
        if guidance["status"] != READING_OK:
            continue
        for item in guidance["items"]:
            if item["direction"] != "burn":
                continue
            if item["pool"] == record["pool"]:
                continue
            reading = record["readings"].get(item["pool"])
            if reading is None or quota_left(reading) is not True:
                continue
            if not item["qualified_models"]:
                continue
            defects.append(Defect(record, item, reading))
    return defects


def read_launches(path: Path) -> list[tuple[int, str, str]]:
    """(line number, launch token, description) for each launch line in the file."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PickLogError(f"{path}: cannot be read ({exc})") from exc
    launches = []
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != 5 or not all(f.strip() for f in fields):
            raise _fail(f"{path}:{number}", "launch line must have five tab-separated fields")
        token, row, kind, round_, model = fields
        launches.append((number, token, f"{row} {kind} r{round_} ({model})"))
    return launches


def check_scratch(scratch: Path) -> tuple[list[Defect], int, bool]:
    """(defects, pick count, anything to check) for one scratch.

    Raises ``PickLogError`` for an unreadable log and for a live launch that
    has no pick record. A scratch with neither file has nothing to check.
    """
    log = scratch / PICKS_FILENAME
    launches_path = scratch / LAUNCHES_FILENAME
    records = read_picks(log) if log.exists() else []
    launches = read_launches(launches_path) if launches_path.exists() else []
    recorded = {r["launch"] for r in records if r["launch"] is not None}
    missing = [
        f"{launches_path}:{number}: live launch {described} has no pick record in {log} "
        f"(launch {token})"
        for number, token, described in launches
        if token not in recorded
    ]
    if missing:
        raise PickLogError("\n".join(missing))
    return find_defects(records), len(records), log.exists() or bool(launches)
