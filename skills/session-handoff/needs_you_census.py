#!/usr/bin/env python3
"""Census open asks in a needs-you markdown file.

The last of an entry's `resolved:` / `reopened:` lines decides its state: the
last `resolved:` closes it (even if it still sits under `## Open asks`), the
last `reopened:` puts it back in the open count, and neither line leaves it
open. Age is today minus the entry's `added:` date.

`## Held by Andrew` and `## Carried, informational` are pointer lines, not
asks, and are ignored.

`--remind` sends one notification listing asks older than 24h that have no
reminder recorded in the last 24h, then records the ping in a small state
file. At most one ping per 24h.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any


SECTION = re.compile(r"(?m)^## (?!#)(.+?)\s*$")
ENTRY = re.compile(r"(?m)^### (NY-\d+)\s+[—–-]\s+(.+)$")
HEADING = re.compile(r"(?m)^### .+$")
FIELD = re.compile(r"^- ([a-z][a-z -]*):\s*(.*)$")
DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
INLINE_FIELD = re.compile(r"\s+·\s+(?=[a-z][a-z -]*:)")

DEFAULT_STATE = Path.home() / ".claude" / "logs" / "session-handoff" / "needs-you-census.json"
NOTIFIER_ENV = "NEEDS_YOU_CENSUS_NOTIFIER"
OVER_21_DAYS = 21
REMIND_AFTER = timedelta(hours=24)


@dataclass(frozen=True)
class Malformed:
    """One unusable heading or entry, reported rather than dropped on the floor."""

    line: int
    reason: str
    ny_id: str | None = None


@dataclass(frozen=True)
class Ask:
    """One well-formed open ask."""

    ny_id: str
    title: str
    added: date
    age_days: int
    key: str
    line: int


@dataclass
class Census:
    """The four figures the close prints, plus any parse problems."""

    open_asks: list[Ask]
    malformed: list[Malformed] = field(default_factory=list)
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def open_count(self) -> int:
        return len(self.open_asks)

    @property
    def oldest(self) -> Ask | None:
        if not self.open_asks:
            return None
        return max(self.open_asks, key=lambda ask: (ask.age_days, -ask.line))

    @property
    def over_21d(self) -> list[Ask]:
        return [ask for ask in self._oldest_first() if ask.age_days > OVER_21_DAYS]

    def due_24h(self, state: dict[str, Any]) -> list[Ask]:
        reminded = state.get("asks") or {}
        due: list[Ask] = []
        for ask in self._oldest_first():
            added_at = datetime(ask.added.year, ask.added.month, ask.added.day, tzinfo=timezone.utc)
            if self.now - added_at <= REMIND_AFTER:
                continue
            last = _parse_timestamp(reminded.get(ask.ny_id))
            if last is not None and self.now - last < REMIND_AFTER:
                continue
            due.append(ask)
        return due

    def _oldest_first(self) -> list[Ask]:
        return sorted(self.open_asks, key=lambda ask: (-ask.age_days, ask.line))


def parse_now(value: str | None) -> datetime:
    """Parse `--now YYYY-MM-DDTHH:MM:SSZ`, or the real clock."""
    if not value:
        return datetime.now(timezone.utc)
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise SystemExit(f"needs_you_census: invalid --now {value!r}") from exc
    return parsed.replace(tzinfo=timezone.utc)


def resolve_notifier(value: str | None) -> Path | None:
    """Resolve --notifier, then NEEDS_YOU_CENSUS_NOTIFIER, then OWNER_NOTIFY_CMD; empty means unset."""
    value = value or os.environ.get(NOTIFIER_ENV) or os.environ.get("OWNER_NOTIFY_CMD")
    if not value:
        return None
    # A path with a slash is cwd-relative; a bare name stays on PATH.
    if "/" in value:
        return Path(value).resolve()
    return Path(value)


def default_state_path() -> Path:
    return DEFAULT_STATE


def _line_number(text: str, offset: int) -> int:
    return text[:offset].count("\n") + 1


def _parse_fields(body: str) -> tuple[dict[str, str], list[str]]:
    """The entry's fields, plus `resolved:` / `reopened:` names in the order seen."""
    fields: dict[str, str] = {}
    lifecycle: list[str] = []
    for line in body.splitlines():
        match = FIELD.match(line)
        if not match:
            continue
        name, value = match.group(1), match.group(2).strip()
        chunks = INLINE_FIELD.split(f"{name}: {value}")
        for chunk in chunks:
            field_match = re.match(r"([a-z][a-z -]*):\s*(.*)$", chunk.strip())
            if not field_match:
                continue
            fields[field_match.group(1)] = field_match.group(2).strip()
            if field_match.group(1) in ("resolved", "reopened"):
                lifecycle.append(field_match.group(1))
    return fields, lifecycle


def _parse_added(value: str | None) -> date | None:
    if not value:
        return None
    match = DATE.search(value)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def parse_needs_you(text: str, now: datetime) -> Census:
    """Walk `## Open asks` / `## Resolved`. A later `## ` heading ends the section."""
    malformed: list[Malformed] = []
    open_asks: list[Ask] = []
    headers = list(SECTION.finditer(text))
    for index, header in enumerate(headers):
        section = header.group(1)
        start = header.end()
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        body = text[start:end]
        if section not in {"Open asks", "Resolved"}:
            continue
        headings = list(HEADING.finditer(body))
        for heading_index, heading in enumerate(headings):
            block_end = (
                headings[heading_index + 1].start()
                if heading_index + 1 < len(headings)
                else len(body)
            )
            line = _line_number(text, start + heading.start())
            entry = ENTRY.match(heading.group(0))
            if entry is None:
                malformed.append(
                    Malformed(
                        line=line,
                        reason=f"malformed heading: {heading.group(0).strip()}",
                    )
                )
                continue
            ny_id = entry.group(1)
            title = entry.group(2).strip()
            fields, lifecycle = _parse_fields(body[heading.end() : block_end])
            # The last of the entry's `resolved:` / `reopened:` lines decides
            # its state: last `resolved:` → closed; last `reopened:` → open;
            # neither → open.
            if lifecycle and lifecycle[-1] == "resolved":
                continue
            if section != "Open asks":
                continue
            added = _parse_added(fields.get("added"))
            if added is None:
                malformed.append(
                    Malformed(line=line, reason="missing or unparseable added date", ny_id=ny_id)
                )
                continue
            age_days = (now.date() - added).days
            open_asks.append(
                Ask(
                    ny_id=ny_id,
                    title=title,
                    added=added,
                    age_days=age_days,
                    key=fields.get("key", ""),
                    line=line,
                )
            )
    return Census(open_asks=open_asks, malformed=malformed, now=now)



def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"last_reminded_at": None, "asks": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"needs_you_census: unreadable state file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"needs_you_census: unreadable state file {path}: not an object")
    asks = data.get("asks")
    if asks is None:
        asks = {}
    if not isinstance(asks, dict):
        raise SystemExit(f"needs_you_census: unreadable state file {path}: asks is not an object")
    return {
        "last_reminded_at": data.get("last_reminded_at"),
        "asks": {str(key): value for key, value in asks.items()},
    }


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, indent=2, sort_keys=True) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)


@contextmanager
def _exclusive_state_lock(state_path: Path):
    """Hold an exclusive flock on a sibling lock file across check-send-save."""
    lock_path = state_path.with_name(state_path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _ask_record(ask: Ask) -> dict[str, Any]:
    return {
        "id": ask.ny_id,
        "title": ask.title,
        "added": ask.added.isoformat(),
        "age_days": ask.age_days,
        "key": ask.key,
    }


def _ask_line(ask: Ask) -> str:
    return f"{ask.ny_id} — {ask.title} — added {ask.added.isoformat()}, {ask.age_days}d"


def format_text(census: Census, due: list[Ask]) -> str:
    lines = [f"open: {census.open_count}"]
    oldest = census.oldest
    if oldest is None:
        lines.append("oldest: none")
    else:
        lines.append(f"oldest: {_ask_line(oldest)}")
    over = census.over_21d
    if not over:
        lines.append("over_21d: none")
    else:
        lines.append("over_21d:")
        lines.extend(f"- {_ask_line(ask)}" for ask in over)
    if not due:
        lines.append("due_24h: none")
    else:
        lines.append("due_24h:")
        lines.extend(f"- {_ask_line(ask)}" for ask in due)
    if census.malformed:
        lines.append("malformed:")
        for item in census.malformed:
            who = f"{item.ny_id}: " if item.ny_id else ""
            lines.append(f"- line {item.line}: {who}{item.reason}")
    return "\n".join(lines) + "\n"


def format_json(census: Census, due: list[Ask]) -> str:
    oldest = census.oldest
    payload = {
        "open_count": census.open_count,
        "oldest": None if oldest is None else _ask_record(oldest),
        "over_21d": [_ask_record(ask) for ask in census.over_21d],
        "due_24h": [_ask_record(ask) for ask in due],
        "malformed": [
            {"line": item.line, "id": item.ny_id, "reason": item.reason}
            for item in census.malformed
        ],
    }
    return json.dumps(payload, indent=2) + "\n"


def pinged_within_24h(state: dict[str, Any], now: datetime) -> bool:
    last = _parse_timestamp(state.get("last_reminded_at"))
    return last is not None and now - last < REMIND_AFTER


def send_reminder(notifier: Path, due: list[Ask]) -> None:
    title = f"{len(due)} open ask(s) older than 24h"
    detail = "\n".join(_ask_line(ask) for ask in due) + "\n"
    try:
        result = subprocess.run(
            [str(notifier), title, "--source", "needs-you-census"],
            input=detail,
            text=True,
            capture_output=True,
            timeout=40,
            check=False,
        )
    except OSError as exc:
        raise SystemExit(f"needs_you_census: notifier failed: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise SystemExit("needs_you_census: notifier timed out") from exc
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip() or f"exit {result.returncode}"
        raise SystemExit(f"needs_you_census: notifier failed: {err}")


def _stamp(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="Path to a needs-you markdown file")
    parser.add_argument(
        "--now",
        metavar="YYYY-MM-DDTHH:MM:SSZ",
        help="Clock for tests; default is the real UTC clock",
    )
    parser.add_argument("--json", action="store_true", help="Machine-readable output")
    parser.add_argument(
        "--remind",
        action="store_true",
        help="Ping once listing due 24h asks, then record the reminder",
    )
    parser.add_argument(
        "--state-file",
        help="Reminder state JSON (default: ~/.claude/logs/session-handoff/needs-you-census.json)",
    )
    parser.add_argument(
        "--notifier",
        help="Notifier command (a path, or a bare name looked up on PATH) taking a title, "
        "a --source flag and the detail on standard input. "
        f"Defaults to ${NOTIFIER_ENV}, then $OWNER_NOTIFY_CMD; empty means unset.",
    )
    args = parser.parse_args(argv)

    path = Path(args.path)
    if not path.is_file():
        print(f"needs_you_census: not a file: {path}", file=sys.stderr)
        return 2

    now = parse_now(args.now)
    census = parse_needs_you(path.read_text(encoding="utf-8"), now)
    state_path = Path(args.state_file) if args.state_file else default_state_path()
    state = load_state(state_path)
    due = census.due_24h(state)

    if args.json:
        sys.stdout.write(format_json(census, due))
    else:
        sys.stdout.write(format_text(census, due))

    if census.malformed:
        for item in census.malformed:
            who = f"{item.ny_id}: " if item.ny_id else ""
            print(f"needs_you_census: line {item.line}: {who}{item.reason}", file=sys.stderr)

    if not args.remind:
        return 0

    notifier = resolve_notifier(args.notifier)
    with _exclusive_state_lock(state_path):
        state = load_state(state_path)
        due = census.due_24h(state)
        if pinged_within_24h(state, now):
            print("already reminded within 24h; sending nothing")
            return 0
        if not due:
            print("no asks due; sending nothing")
            return 0
        if notifier is None:
            print("needs_you_census: no owner notifier configured; reminder skipped", file=sys.stderr)
            return 0
        send_reminder(notifier, due)
        stamp = _stamp(now)
        asks = dict(state.get("asks") or {})
        for ask in due:
            asks[ask.ny_id] = stamp
        save_state(
            state_path,
            {"last_reminded_at": stamp, "asks": asks},
        )
        print("reminded: " + ", ".join(ask.ny_id for ask in due))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
