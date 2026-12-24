#!/usr/bin/env python3
"""Close-ask write-rail check (CS10 — CQ7 re-minted CONFIRMED by the #342
build-as-charted election).

Normative sources:
  `<roadmaps>/wave-current.md` § Queue CQ row CQ7 / § Queue CS row
    CS10 — "after the step-3b escalation election, a close poses no
    AskUserQuestion in ANY mode; a mid-close question defaults to its
    conservative arm and rides NEEDS-YOU."
  `<roadmaps>/wave-current.md` § Session #339 externally-caught
    error (1) — the live failure this rail exists to close: an interactive
    `--write` close blocked on an `AskUserQuestion` while nobody was
    attending, and the session died unstamped (memory
    `blocking-ask-inside-close-write-killed-339`).
  This SKILL.md § *The close-ask rule holds in every mode* (added CS10) and
    § *Write-back*, step 6 — the mechanized write-rail checks run on every
    close before the SoT lands.

This module is the pure-function core of that check: given a session's own
ORDERED tool-use events, it decides whether an `AskUserQuestion` tool-use
landed after the escalation-review marker — the `close-escalation-reviewer`
sub-agent spawn that step 3b(a) runs unconditionally, in every mode
(headless or interactive; § *Headless-close mode*: "the close-escalation-
reviewer still runs"). It calls `git` nowhere; the CLI is the one I/O
boundary, reading a session JSONL path.

D1 (the marker shape, this row's own build, 2026-09-11): the escalation-
review marker is an `Agent` tool-use whose `input.subagent_type ==
"close-escalation-reviewer"` — the on-disk shape a real spawn actually takes
in a live session host transcript (`<session-root>/<project>/
<session-id>.jsonl`, 2026-09-08):
`message.content: [{"type": "tool_use", "name": ..., "input": {...}}]`.
Not a bare `Task`/`subagent_type` guess — this harness's own spawn tool is
literally named `Agent`. Reversible: a future harness rename touches one
constant pair, not a rewrite. Blast radius: narrows the marker detector's
match, nothing else.

D2 (fail-closed on an absent marker): a transcript carrying no
close-escalation-reviewer spawn FAILs — it never PASSes on "no ask found
after nothing." The rail cannot verify the rule held for a close whose own
boundary it cannot locate; this is the row's own OUTCOME's "marker absent
→ FAIL closed." Reversible: one branch. Blast radius: a truncated or
malformed transcript now STOPs a close instead of certifying it blind.

D3 (REFUSE on non-session-file input): each input expands and resolves
strictly once, then must fall in the canonical-target union of both declared
session roots unless `--allow-path` is given for a fixture. Allowed roots
resolve non-strictly; an absent unused root does not reject the other root.
The supplied close-roots document is decoded once by the physically loaded
close_roots_contract.py. Public root
tuples retain their concrete types and construct roots with the current home
on each call. Invalid source refuses as a whole, including with the fixture
flag; there is no ambient selector or fallback. Input resolution, reading and
evidence stay here, including the existing resolve-then-read race boundary.
Non-UTF-8 input REFUSEs too — a distinct exit code from FAIL, never a
silent clean PASS on the wrong kind of input.

A spawned sub-agent's own actions are a SEPARATE transcript file under this
harness (`<session>/subagents/agent-*.jsonl`), never inlined here — but a
line's `isSidechain` is still read STRICTLY as the JSON boolean `True` (never
truthy-coerced on some other value) and excluded when it is. An inline
sidechain line (an earlier harness generation's shape) is a sub-agent's own
action, never this session's own.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import sys
import stat
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "lanes"))

from spawn_fields import split_trailing_attribution

AGENT_TOOL_NAME = "Agent"
ASK_TOOL_NAME = "AskUserQuestion"
MARKER_SUBAGENT_TYPE = "close-escalation-reviewer"

_overrides_spec = importlib.util.spec_from_file_location(
    "close_ask_overrides", Path(__file__).resolve().parent.parent / "_lib" / "overrides.py"
)
overrides = importlib.util.module_from_spec(_overrides_spec)
sys.modules[_overrides_spec.name] = overrides
_overrides_spec.loader.exec_module(overrides)


class _DeclarationError(OSError):
    """Narrow source-loader error before the private decoder is available."""

    def __init__(self, reason: str):
        super().__init__("invalid session-root declaration")
        self.reason = reason


def _load_roots_contract():
    directory = Path(__file__).resolve().parent
    helper = directory / "close_roots_contract.py"
    try:
        parent_mode = directory.lstat().st_mode
        physical_parent = directory.resolve()
        helper_mode = helper.lstat().st_mode
    except FileNotFoundError as exc:
        raise _DeclarationError("missing") from exc
    except OSError as exc:
        raise _DeclarationError("unreadable") from exc
    if not stat.S_ISDIR(parent_mode) or physical_parent != directory:
        raise _DeclarationError("provenance")
    if not stat.S_ISREG(helper_mode):
        raise _DeclarationError("provenance")
    spec = importlib.util.spec_from_file_location("_close_roots_contract", helper)
    module = importlib.util.module_from_spec(spec)
    try:
        source = helper.read_bytes()
    except OSError as exc:
        raise _DeclarationError("unreadable") from exc
    # Only source I/O is translated; syntax and implementation failures propagate.
    exec(compile(source, str(helper), "exec"), module.__dict__)
    return module


_declaration_error = None
try:
    _roots_contract = _load_roots_contract()
    _DeclarationError = _roots_contract._DeclarationError
    SESSIONS_ROOT_PARTS, OMP_SESSIONS_ROOT_PARTS = _roots_contract._load(
        overrides.toolkit_override_path("close-roots.json")
    )
except _DeclarationError as exc:
    if __name__ != "__main__":
        raise
    _declaration_error = exc

LEDGER_AGENTS = {"agent://close-escalation-reviewer", "agent://CloseEscalation"}


@dataclass(frozen=True)
class ToolUseEvent:
    """One tool-use call, in transcript order. `index` is the event's own
    ordinal AMONG TOOL-USE EVENTS (not the JSONL line number) — the unit
    both the marker search and the violation report key off."""

    index: int
    name: str
    subagent_type: str | None


def iter_tool_uses(text: str) -> list[ToolUseEvent]:
    """Extract ordered tool-use events from a session JSONL's raw text.

    Only top-level (non-sidechain) assistant `tool_use` blocks count (see
    module docstring, D1's sidechain note). A blank or malformed JSON line
    is skipped, never raised — an occasional unparseable line is noise in a
    transcript this size, not grounds to abort the whole scan."""
    events: list[ToolUseEvent] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("isSidechain") is True:
            continue
        content = (obj.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name = block.get("name")
            if not isinstance(name, str):
                continue
            inp = block.get("input")
            subagent_type = inp.get("subagent_type") if isinstance(inp, dict) else None
            events.append(ToolUseEvent(index=len(events), name=name, subagent_type=subagent_type))
    return events


def find_marker_index(events: list[ToolUseEvent]) -> int | None:
    """The index of the FIRST close-escalation-reviewer spawn, or `None` if
    the transcript carries no such event (see D2: fail-closed)."""
    for event in events:
        if event.name == AGENT_TOOL_NAME and event.subagent_type == MARKER_SUBAGENT_TYPE:
            return event.index
    return None


def check_close_ask_rail(events: list[ToolUseEvent]) -> tuple[bool, list[str]]:
    """The mechanical close-ask write-rail check. Returns `(passed,
    violations)`; `violations` is empty iff `passed`.

    FAILs when the marker is absent (D2) or when at least one
    `AskUserQuestion` tool-use follows it, naming every offending event.
    PASSes only when the marker is present and nothing follows it."""
    marker = find_marker_index(events)
    if marker is None:
        return False, [
            "no close-escalation-reviewer spawn found in this transcript — "
            "cannot verify the post-election rule (fail closed)"
        ]
    violations = [
        f"AskUserQuestion at tool-use #{event.index} (after the "
        f"escalation-review marker at #{marker})"
        for event in events
        if event.index > marker and event.name == ASK_TOOL_NAME
    ]
    return (len(violations) == 0), violations


def _timestamp(value: object) -> dt.datetime | None:
    """Normalize record and ledger timestamps to UTC; invalid values fail closed."""
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            seconds = value / 1000 if value > 10_000_000_000 else value
            return dt.datetime.fromtimestamp(seconds, tz=dt.timezone.utc)
        if isinstance(value, str):
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo else None
    except (OverflowError, ValueError):
        pass
    return None


def _close_ledger_fields(line: str) -> list[str]:
    """Remove optional attribution fields from one close-ledger row."""
    fields, _, _ = split_trailing_attribution(line.split("\t"), 5)
    return fields


def _ledger_marker(text: str) -> tuple[dt.datetime | None, set[str], str | None]:
    """Read only timestamp, role and agent from the five-column close ledger.

    The third (model) field is deliberately never inspected. Reject the
    entire input if any nonblank row differs from the close-ledger shape.
    Return every qualifying agent name so the transcript can corroborate
    that the ledger claim came from a matching reviewer task call.
    """
    markers: list[tuple[dt.datetime, str]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = _close_ledger_fields(line)
        if len(fields) != 5:
            return None, set(), "spawn ledger is not a five-column close ledger"
        timestamp, role, agent = fields[0], fields[3], fields[4]
        if role == "reviewer" and agent in LEDGER_AGENTS:
            parsed = _timestamp(timestamp)
            if parsed is None:
                return None, set(), "reviewer marker has no valid timestamp"
            markers.append((parsed, agent.removeprefix("agent://")))
    return (
        min((timestamp for timestamp, _ in markers), default=None),
        {name for _, name in markers},
        None,
    )


def _omp_evidence(text: str) -> tuple[list[dt.datetime | None], list[tuple[str, dt.datetime | None]]]:
    """Extract asks and host-recorded reviewer task calls from a session host transcript."""
    asks: list[dt.datetime | None] = []
    reviewer_tasks: list[tuple[str, dt.datetime | None]] = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict) or record.get("type") != "message":
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        if message.get("role") != "assistant":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "toolCall":
                continue
            host_ts = _timestamp(record.get("timestamp") or message.get("timestamp"))
            if block.get("name") == "ask":
                asks.append(host_ts)
                continue
            if block.get("name") != "task":
                continue
            arguments = block.get("arguments")
            tasks = arguments.get("tasks") if isinstance(arguments, dict) else None
            if not isinstance(tasks, list):
                continue
            for task in tasks:
                if not isinstance(task, dict) or task.get("agent") != "reviewer":
                    continue
                name = task.get("name")
                if isinstance(name, str):
                    reviewer_tasks.append((name, host_ts))
    return asks, reviewer_tasks


def check_omp_close_ask_rail(
    text: str,
    marker: dt.datetime | None,
    ledger_agent_names: set[str],
) -> tuple[bool, list[str]]:
    asks, reviewer_tasks = _omp_evidence(text)
    if marker is None:
        return False, ["no close-escalation-reviewer spawn found (fail closed)"]
    corroborated = [
        timestamp for name, timestamp in reviewer_tasks if name in ledger_agent_names
    ]
    if not corroborated:
        return False, [
            "uncorroborated spawn-ledger claim: no matching reviewer task "
            "tool call in this session host transcript (fail closed)"
        ]
    host_times = [timestamp for timestamp in corroborated if timestamp is not None]
    if len(host_times) != len(corroborated):
        return False, ["cannot establish ordering for a session host reviewer task"]
    host_marker = min(host_times)
    if any(ask is None or ask == host_marker for ask in asks):
        return False, ["cannot establish ordering for a session host ask"]
    violations = [
        f"ask after escalation-review marker ({ask.isoformat()})"
        for ask in asks
        if ask > host_marker
    ]
    return not violations, violations


def _sessions_root() -> Path:
    return _roots_contract._home_root(SESSIONS_ROOT_PARTS)


def _resolve_session_path(raw: str, allow_path: bool) -> tuple[Path | None, str | None]:
    """The CLI's REFUSE boundary (D3). Resolve exactly ONCE, strictly, and
    containment-check against `_sessions_root()` unless `--allow-path` is
    given. Returns `(resolved_path, refusal_reason)` — exactly one is
    `None`."""
    path = Path(raw).expanduser()
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        return None, f"could not resolve path: {exc}"
    if not allow_path:
        roots = (_sessions_root(), _roots_contract._home_root(OMP_SESSIONS_ROOT_PARTS))
        if not any(resolved.is_relative_to(root.resolve()) for root in roots):
            return None, (
                f"refusing non-session-file input: {resolved} does not "
                f"resolve under either session root (pass --allow-path for "
                "a fixture)"
            )
    return resolved, None


def _resolve_spawn_ledger_path(raw: str, allow_path: bool) -> tuple[Path | None, str | None]:
    """Resolve a ledger once and enforce the same roots as session input."""
    path = Path(raw).expanduser()
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        return None, f"could not resolve spawn ledger path: {exc}"
    if not allow_path:
        roots = (_sessions_root(), _roots_contract._home_root(OMP_SESSIONS_ROOT_PARTS))
        if not any(resolved.is_relative_to(root.resolve()) for root in roots):
            return None, (
                f"refusing spawn-ledger input: {resolved} does not resolve "
                "under either session root (pass --allow-path for a fixture)"
            )
    return resolved, None


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="close_ask_rail.py",
        description=(
            "Close-ask write-rail check: PASS/FAIL/REFUSE a session "
            "transcript against the rule that no AskUserQuestion tool-use "
            "follows the escalation-review marker, in any mode. See this "
            "module's docstring and SKILL.md's close-ask-rule section for "
            "the normative rule."
        ),
    )
    parser.add_argument("session_file", help="Path to a session JSONL transcript.")
    parser.add_argument("--spawn-ledger", help="Path to a five-column session host close spawns.tsv.")
    parser.add_argument(
        "--allow-path",
        action="store_true",
        help="Skip session-root containment checks (fixtures/tests only).",
    )
    args = parser.parse_args(argv)
    if _declaration_error is not None:
        print("REFUSE")
        print(f"  {_declaration_error}", file=sys.stderr)
        return 2

    resolved, reason = _resolve_session_path(args.session_file, args.allow_path)
    if reason is not None:
        print("REFUSE")
        print(f"  {reason}", file=sys.stderr)
        return 2

    try:
        text = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print("REFUSE")
        print(f"  could not read {resolved} as a UTF-8 session transcript: {exc}", file=sys.stderr)
        return 2

    marker = None
    ledger_agent_names: set[str] = set()
    if args.spawn_ledger:
        ledger_path, ledger_path_error = _resolve_spawn_ledger_path(
            args.spawn_ledger, args.allow_path
        )
        if ledger_path_error is not None:
            print("REFUSE")
            print(f"  {ledger_path_error}", file=sys.stderr)
            return 2
        try:
            ledger_text = ledger_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print("REFUSE")
            print(f"  could not read spawn ledger: {exc}", file=sys.stderr)
            return 2
        marker, ledger_agent_names, ledger_error = _ledger_marker(ledger_text)
        if ledger_error:
            print("FAIL")
            print(f"  {ledger_error}")
            return 1

    events = iter_tool_uses(text)
    if find_marker_index(events) is not None:
        passed, violations = check_close_ask_rail(events)
    elif marker is not None or args.spawn_ledger:
        passed, violations = check_omp_close_ask_rail(text, marker, ledger_agent_names)
    else:
        passed, violations = check_close_ask_rail(events)
    print("PASS" if passed else "FAIL")
    for v in violations:
        print(f"  {v}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(_main())
