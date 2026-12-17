#!/usr/bin/env python3
"""anthropic_usage.py — the Claude plan meter: reading types, parsing, formatting.

A reading comes from one of two sources, in this order:

1. a usage JSON file the caller supplies (`--usage-file`), holding the JSON
   object the plan's usage call returns;
2. otherwise the live reader, one file outside the lanes part
   (`scripts/anthropic_usage_live.py`), when this tree carries it.

With neither, the reading is UNAVAILABLE. This module reads no stored login and
opens no network connection. See `meter_board.py` for how a reading is carried
into the seat-open/kickoff board.

Payload shape (re-verify before trusting — this module does not cache the
shape, only one successful live reading's `checked_at`, for the AGE line on a
later failure):
  Top-level keys include `five_hour`, `seven_day`, `seven_day_opus`,
  `limits`, `extra_usage`, `spend`, `seven_day_breakdown`, plus unrelated
  feature-flag keys this module ignores.
  `five_hour` / `seven_day` / `seven_day_opus` are each either `null` or an
  object carrying `utilization`, `resets_at`, `limit_dollars`,
  `used_dollars`, `remaining_dollars`, `locked_reason`.
  `limits` is a LIST of objects, each carrying `kind`, `group`, `percent`,
  `severity`, `resets_at`, `scope`, `is_active`. The per-model
  `weekly_scoped` cap (measured live: percent 18, `scope.model.display_name`
  "Fable") is invisible in the scalars above it — this is why active limits
  are read from `limits[]` keyed on `is_active`, never inferred from
  `five_hour`/`seven_day` alone.
  `extra_usage` carries `is_enabled`, `monthly_limit`, `used_credits`,
  `utilization`.
  Any of the above may be absent at a given run — that is data, not a
  defect; every reader here degrades to UNAVAILABLE or omission rather than
  guessing a shape.

CLI:
    python3 anthropic_usage.py [--json] [--usage-file <path>]
                                [--token-command <cmd>] [--timeout N]
                                [--cache-file <path>]

`--token-command` and `--timeout` are handed to the live reader; they do nothing
without it, or when `--usage-file` is given. A supplied file is stamped with its
own modification time as `checked_at` and is never written to the cache.

Exit 0 and prints the board (or one JSON object with `--json`) on success.
Exit 1 and prints `UNAVAILABLE` (or `{"status": "UNAVAILABLE", ...}` with
`--json`), together with the AGE of the last reading this process could
still refresh — the cached `checked_at`, or `unknown` when no cache exists
— and a NAMED refusal string, on any failure: no source, an unreadable or
unparseable file, or any refusal the live reader raises. Never prints or
infers `0`.

The default cache spelling comes from the supplied paths/meters
declaration and expands once at import. Explicit cache paths still win.
Invalid supplied source raises OSError on import; the direct CLI parses first
and renders a distinct UNAVAILABLE without token/cache/HTTP I/O.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import stat
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]

#: The one live reader file. It is not part of the lanes package.
LIVE_READER_PATH = ROOT / "scripts" / "anthropic_usage_live.py"

_overrides_spec = importlib.util.spec_from_file_location(
    "usage_overrides", ROOT / "skills" / "_lib" / "overrides.py"
)
overrides = importlib.util.module_from_spec(_overrides_spec)
sys.modules[_overrides_spec.name] = overrides
_overrides_spec.loader.exec_module(overrides)

DEFAULT_TIMEOUT = 10


class _DeclarationError(OSError):
    def __init__(self, reason: str):
        super().__init__("invalid close-paths-meter declaration")
        self.reason = reason


def _declaration_helper():
    """Fresh source load from the physical checkout's lanes directory."""
    parent = ROOT / "scripts" / "lanes"
    helper = parent / "close_paths_meter_contract.py"
    try:
        if not stat.S_ISDIR(parent.lstat().st_mode) or parent.resolve() != parent:
            raise _DeclarationError("provenance")
        if not stat.S_ISREG(helper.lstat().st_mode):
            raise _DeclarationError("provenance")
        source = helper.read_bytes()
    except _DeclarationError:
        raise
    except FileNotFoundError as exc:
        raise _DeclarationError("missing") from exc
    except OSError as exc:
        raise _DeclarationError("unreadable") from exc
    spec = importlib.util.spec_from_file_location("_close_paths_meter_contract", helper)
    if spec is None or spec.loader is None:
        raise _DeclarationError("loader")
    module = importlib.util.module_from_spec(spec)
    exec(compile(source, str(helper), "exec"), module.__dict__)
    return module


_declaration_error = None
try:
    _contract = _declaration_helper()
    _DeclarationError = _contract._DeclarationError
    _declaration = _contract._load(overrides.toolkit_override_path("close-paths-meter.json"))
    # Same concrete Path and import-time HOME semantics, not a live default.
    DEFAULT_CACHE_PATH = Path(_declaration[0][2]).expanduser()
except _DeclarationError as exc:
    if __name__ != "__main__":
        raise
    _declaration_error = exc

UNAVAILABLE = "UNAVAILABLE"

#: Named refusal strings (grep-able). The token, 401 and network names are
#: raised by the live reader; there is no "refresh and retry" outcome.
REFUSAL_TOKEN_UNAVAILABLE = "anthropic_usage_token_unavailable"
REFUSAL_TOKEN_EXPIRED = "anthropic_usage_token_expired"
REFUSAL_UNAUTHORIZED = "anthropic_usage_unauthorized"
REFUSAL_NETWORK = "anthropic_usage_network_error"
REFUSAL_UNPARSEABLE = "anthropic_usage_unparseable"
REFUSAL_NO_LIVE_READER = "anthropic_usage_no_live_reader"
REFUSAL_FILE_UNREADABLE = "anthropic_usage_file_unreadable"

#: The scalar top-level keys this module surfaces under `--json`. Excludes
#: the "number of unrelated feature-flag keys" the measured payload also
#: carries — this module names only the keys its docstring documents.
SCALAR_KEYS: tuple[str, ...] = (
    "five_hour",
    "seven_day",
    "seven_day_opus",
    "extra_usage",
    "spend",
    "seven_day_breakdown",
)


class UsageUnavailable(Exception):
    """Raised for every failure mode this module recognizes. `refusal` is
    one of the named `REFUSAL_*` strings above; `detail` is the
    human-readable cause, never fabricated, always naming what was actually
    observed."""

    def __init__(self, refusal: str, detail: str):
        super().__init__(detail)
        self.refusal = refusal
        self.detail = detail


def utc_now_stamp(now: Optional[datetime] = None) -> str:
    """UTC `YYYY-MM-DDTHH:MM:SSZ`, the `checked_at` shape this module and
    its caller (`meter_board.py`) share."""
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_usage(raw: str, source: str) -> dict[str, Any]:
    """The payload in `raw`, which must be one JSON object. `source` names the
    text in the refusal."""
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError, RecursionError) as exc:
        raise UsageUnavailable(REFUSAL_UNPARSEABLE, f"{source} is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise UsageUnavailable(REFUSAL_UNPARSEABLE, f"{source} is not a JSON object")
    return payload


def read_usage_file(path: Path) -> tuple[dict[str, Any], str]:
    """(payload, checked_at) from a supplied usage file. `checked_at` is the
    file's modification time, so an old file never reads as a fresh sample."""
    try:
        info = path.stat()
        # A FIFO would block the read, so only a regular file is opened.
        if not stat.S_ISREG(info.st_mode):
            raise UsageUnavailable(REFUSAL_FILE_UNREADABLE, f"usage file is not a regular file: {path}")
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise UsageUnavailable(REFUSAL_FILE_UNREADABLE, f"usage file cannot be read: {exc}") from exc
    modified = datetime.fromtimestamp(info.st_mtime, timezone.utc)
    return parse_usage(raw, "usage file"), utc_now_stamp(modified)


def load_live_reader() -> Optional[ModuleType]:
    """The live reader module, or None when this tree does not carry it. Loaded
    by path, so nothing here needs the file to exist."""
    if not LIVE_READER_PATH.is_file():
        return None
    spec = importlib.util.spec_from_file_location(LIVE_READER_PATH.stem, LIVE_READER_PATH)
    module = importlib.util.module_from_spec(spec)
    # The reader raises this module's own types, under whatever name it was imported.
    module.usage = sys.modules[__name__]
    spec.loader.exec_module(module)
    return module


def active_limits(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Every `limits[]` entry with `is_active` the JSON boolean `True` —
    strict, never Python truthiness on some other value. A missing or non-list
    `limits` key returns `[]` — handled, not a traceback."""
    limits = payload.get("limits")
    if not isinstance(limits, list):
        return []
    return [entry for entry in limits if isinstance(entry, dict) and entry.get("is_active") is True]


def scoped_model_name(limit: dict[str, Any]) -> Optional[str]:
    """`scope.model.display_name` when present and non-blank, else None —
    the `weekly_scoped` (Fable) shape the measured payload carries."""
    scope = limit.get("scope")
    model = scope.get("model") if isinstance(scope, dict) else None
    name = model.get("display_name") if isinstance(model, dict) else None
    return name if isinstance(name, str) and name.strip() else None


def scalars(payload: dict[str, Any]) -> dict[str, Any]:
    """The documented scalar keys present in `payload`, unpacked — never the
    whole raw blob, which also carries unrelated feature-flag keys."""
    return {key: payload[key] for key in SCALAR_KEYS if key in payload}


def _format_scalar_line(label: str, block: Any) -> str:
    if not isinstance(block, dict):
        return f"  {label}: {UNAVAILABLE} (missing from payload)"
    util = block.get("utilization")
    resets_at = block.get("resets_at", "unknown")
    if util is None:
        return f"  {label}: {UNAVAILABLE} (no utilization)"
    return f"  {label}: {util}% (resets {resets_at})"


def format_board(payload: dict[str, Any], checked_at: str) -> str:
    """The text board: 5h/7d utilization with reset
    times, then one line per ACTIVE `limits[]` entry naming its `kind`,
    `percent`, `resets_at`, and — when present — its scoped model."""
    lines = [f"Claude plan meter (checked {checked_at}):"]
    lines.append(_format_scalar_line("5h", payload.get("five_hour")))
    lines.append(_format_scalar_line("7d", payload.get("seven_day")))
    limits = active_limits(payload)
    if not limits:
        lines.append("  limits: none active")
    for limit in limits:
        kind = limit.get("kind", "unknown")
        percent = limit.get("percent")
        resets_at = limit.get("resets_at", "unknown")
        model = scoped_model_name(limit)
        suffix = f" [{model}]" if model else ""
        # A missing or None percent renders as a bare UNAVAILABLE, never
        # "UNAVAILABLE%" — the "never guess a zero" contract extends to
        # never printing a percent sign on a value that is not a percent.
        percent_display = f"{percent}%" if percent is not None else UNAVAILABLE
        lines.append(f"  limit {kind}{suffix}: {percent_display} (resets {resets_at})")
    return "\n".join(lines)


def load_cache(cache_path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_cache(cache_path: Path, payload: dict[str, Any], checked_at: str) -> None:
    """Best-effort only — a cache write failure never fails the read that
    triggered it; this is the AGE line's source on a LATER failed read, not
    load-bearing for this one."""
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"checked_at": checked_at, "payload": payload}, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


@dataclass(frozen=True)
class UsageReading:
    """The result `run()` returns — success or a fully-named failure, never
    a zero standing in for either."""

    status: str  # "ok" or UNAVAILABLE
    checked_at: str
    raw: Optional[dict[str, Any]] = None
    refusal: Optional[str] = None
    detail: Optional[str] = None
    last_reading_age: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def run(
    token_command: Any = None,
    timeout: int = DEFAULT_TIMEOUT,
    *,
    usage_file: Optional[str] = None,
    cache_path: Optional[Path] = None,
    now: Optional[datetime] = None,
    **live_options: Any,
) -> UsageReading:
    """The one call both the CLI and `meter_board.py` use: the supplied file or
    the live reader, cache on a live success, named refusal plus age on any
    failure. A supplied file never falls back to the live reader.
    `live_options` are the live reader's own injectable seams."""
    cache_path = cache_path or DEFAULT_CACHE_PATH
    checked_at = utc_now_stamp(now)
    try:
        if usage_file is not None:
            payload, checked_at = read_usage_file(Path(usage_file).expanduser())
        else:
            reader = load_live_reader()
            if reader is None:
                raise UsageUnavailable(
                    REFUSAL_NO_LIVE_READER,
                    "no usage file was supplied and this install has no live reader",
                )
            payload = reader.read_usage(token_command, timeout, now=now, **live_options)
    except UsageUnavailable as exc:
        cached = load_cache(cache_path)
        age = (cached or {}).get("checked_at") or "unknown"
        return UsageReading(
            status=UNAVAILABLE,
            checked_at=checked_at,
            refusal=exc.refusal,
            detail=exc.detail,
            last_reading_age=age,
        )
    if usage_file is None:
        save_cache(cache_path, payload, checked_at)
    return UsageReading(status="ok", checked_at=checked_at, raw=payload)


def _main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="anthropic_usage.py",
        description="Read the Claude plan meter (5h/7d utilization + active limits).",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object instead of the board")
    parser.add_argument(
        "--usage-file",
        default=None,
        help="read the usage JSON from this file instead of the live reader",
    )
    parser.add_argument(
        "--token-command",
        default=None,
        help="override the live reader's login read (shell string; no stdin; prints the credential JSON)",
    )
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="HTTP timeout in seconds")
    parser.add_argument(
        "--cache-file",
        default=None,
        help=(
            f"path for the last-successful-reading cache (default: {_declaration[0][2]})"
            if _declaration_error is None else
            f"path for the last-successful-reading cache (default unavailable: {_declaration_error})"
        ),
    )
    args = parser.parse_args(argv)

    if _declaration_error is not None:
        reading = UsageReading(
            status=UNAVAILABLE,
            checked_at=utc_now_stamp(),
            refusal="close_paths_meter_declaration_invalid",
            detail=str(_declaration_error),
            last_reading_age="unknown",
        )
    else:
        cache_path = Path(args.cache_file).expanduser() if args.cache_file else DEFAULT_CACHE_PATH
        reading = run(
            token_command=args.token_command,
            timeout=args.timeout,
            usage_file=args.usage_file,
            cache_path=cache_path,
        )

    if not reading.ok:
        if args.json:
            print(
                json.dumps(
                    {
                        "status": UNAVAILABLE,
                        "checked_at": reading.checked_at,
                        "refusal": reading.refusal,
                        "detail": reading.detail,
                        "last_reading_age": reading.last_reading_age,
                    },
                    indent=2,
                )
            )
        else:
            print(
                f"{UNAVAILABLE} (last cached reading: {reading.last_reading_age}) "
                f"— {reading.refusal}: {reading.detail}"
            )
        return 1

    if args.json:
        out = {"status": "ok", "checked_at": reading.checked_at}
        out.update(scalars(reading.raw))
        out["active_limits"] = active_limits(reading.raw)
        print(json.dumps(out, indent=2))
    else:
        print(format_board(reading.raw, reading.checked_at))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
