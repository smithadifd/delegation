#!/usr/bin/env python3
"""Error ledger — failed tool results for one second-family session.

Reads one session log through the usage facade (`scripts/lane_engine_identity.py`,
entry ``U``, operations ``sessions_root`` and ``records``). It does not parse
the log and does not repeat the adapter's failed-result filters. On an ok
response it prints one line per failed result:

    <time> · <exit_code> · <command head>

then ``Total non-zero tool exits: <k>``. An empty failed-result list is that
footer with ``k`` = 0. An unavailable log (or a facade refusal) is not that
footer: stdout is exactly ``session records unavailable``. An ok response
whose ``utf8_clean`` is false is the strict-decode failure from before the
adapter read the log: nothing on stdout, one ``not valid UTF-8`` line on
stderr, exit 1. That log never prints a report or a zero total.

CLI: ``python3 omp_error_ledger.py [--allow-path] <session.jsonl>``

Path rule, in order: ask the adapter for ``sessions_root``, resolve the given
path once (``Path.resolve(strict=True)``), refuse unless that resolved path
is under the adapter root (``--allow-path`` is the fixture escape), and only
then pass that same resolved path to ``records``.

The root comes from the adapter, not from a hardcoded home. The refusal
names that root as the adapter supplied it: ``refusing path not under the
adapter sessions root <root>/: <path>``, exit 2. ``HOME`` still steers
both the caller's path and the adapter root together, because the adapter
resolves the root from the process home. That is the hermetic accept path,
not a control against a caller who already owns the process environment.

The path is resolved exactly once per invocation, strictly, and that object
is reused for the containment check, the file check, and the records call.
``strict=True`` is required: the default falls back to an unresolved path on
``OSError`` and would reopen the symlink-swap window.

Stdlib only, plus the verified facade. Never commits a live transcript.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

UNAVAILABLE_LINE = "session records unavailable\n"


class SessionRecordsUnavailable(Exception):
    """The usage facade could not return session records."""


def _usage_facade():
    name = "_omp_error_ledger_usage"
    module = sys.modules.get(name)
    if module is not None:
        return module
    path = Path(__file__).resolve().parents[2] / "scripts" / "lane_engine_identity.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SessionRecordsUnavailable(path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _adapter_sessions_root() -> Path:
    facade = _usage_facade()
    try:
        response = facade.engine_call("U", "sessions_root", {})
    except facade.Refusal as exc:
        raise SessionRecordsUnavailable(str(exc)) from exc
    return Path(response["sessions_root"])


def scan_session(path: Path) -> list[tuple[str, int, str]]:
    """Return ``(time, exit_code, command_head)`` from the adapter's failed results.

    Does not parse the log. Unavailable and a facade refusal raise
    ``SessionRecordsUnavailable`` rather than returning an empty list.
    ``utf8_clean`` false raises ``UnicodeDecodeError``, the failure a strict
    UTF-8 open raised before the adapter decoded with replacement.
    """
    facade = _usage_facade()
    try:
        response = facade.engine_call("U", "records", {"path": str(path)})
    except facade.Refusal as exc:
        raise SessionRecordsUnavailable(str(exc)) from exc
    if response.get("status") != "ok":
        raise SessionRecordsUnavailable(path)
    if response.get("utf8_clean") is not True:
        raise UnicodeDecodeError("utf-8", bytes([0xFF]), 0, 1, "invalid start byte")
    return [
        (item["time"], item["exit_code"], item["command_head"])
        for item in response["failed_results"]
    ]


def format_report(exits: list[tuple[str, int, str]]) -> str:
    lines = [f"{ts} · {code} · {head}" for ts, code, head in exits]
    lines.append(f"Total non-zero tool exits: {len(exits)}")
    return "\n".join(lines) + "\n"


def _print_unavailable() -> int:
    print(f"omp_error_ledger.py: {UNAVAILABLE_LINE}", end="", file=sys.stderr)
    sys.stdout.write(UNAVAILABLE_LINE)
    return 2


def _is_under_sessions(resolved: Path, sessions_root: Path) -> bool:
    """True when an already-resolved path sits inside ``sessions_root``.

    *resolved* must already be the output of one ``Path.resolve(strict=True)``.
    This function resolves the adapter root for the containment comparison and
    does not resolve *resolved* again.
    """
    try:
        resolved.relative_to(sessions_root.resolve())
    except ValueError:
        return False
    return True


def _main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in ("-h", "--help"):
        print(
            "usage: omp_error_ledger.py [--allow-path] <session.jsonl>",
            file=sys.stderr,
        )
        return 0
    allow_path = "--allow-path" in args
    positional = [a for a in args if a != "--allow-path"]
    if len(positional) != 1 or positional[0] in ("-h", "--help"):
        print(
            "usage: omp_error_ledger.py [--allow-path] <session.jsonl>",
            file=sys.stderr,
        )
        return 0 if positional and positional[0] in ("-h", "--help") else 2
    try:
        sessions_root = _adapter_sessions_root()
    except SessionRecordsUnavailable:
        return _print_unavailable()
    path = Path(positional[0]).expanduser()
    # Resolve exactly once, strictly. Containment, the file check, and the
    # records call all reuse this object.
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        print(f"omp_error_ledger.py: no such file: {path}", file=sys.stderr)
        return 1
    if not allow_path and not _is_under_sessions(resolved, sessions_root):
        print(
            f"omp_error_ledger.py: refusing path not under "
            f"the adapter sessions root {sessions_root}/: {path}",
            file=sys.stderr,
        )
        return 2
    if not resolved.is_file():
        print(f"omp_error_ledger.py: no such file: {path}", file=sys.stderr)
        return 1
    try:
        exits = scan_session(resolved)
    except UnicodeDecodeError:
        print(f"omp_error_ledger.py: not valid UTF-8: {path}", file=sys.stderr)
        return 1
    except SessionRecordsUnavailable:
        return _print_unavailable()
    sys.stdout.write(format_report(exits))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
