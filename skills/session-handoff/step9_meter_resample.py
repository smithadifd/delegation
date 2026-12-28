#!/usr/bin/env python3
"""Final meter resample — session-handoff's close-time rail that a stamp's
meter line was sampled immediately before the SoT write, not carried from
earlier in the sitting (CC5; session #279 addendum 2 item 3; session #280
retro finding 9).

Normative sources:
  Session #280 retro finding 9 — build-pool meter stamped 0% while it
    read 23% at write time (35% by retro). Carrying an earlier sample
    into the stamp is the defect; final resampling and failing the write
    on a mismatch is the rail.
  SKILL.md § 6 — immediately before writing, the caller supplies the
    drafted claims and fresh samples. `close-paths-meter.json` determines
    which keys require a reading and which are advisory.
  `pr_count_autodiff.py` / `pr_head_sha_check.py` — the sibling shape:
    pure-function core, caller-assembled JSON, CLI stdin/file, PASS/FAIL
    exit 0/1, no live meter command inside the module.

Example keys for the four meter roles:

  omp_usage         host usage
  grok_build        build-pool meter
  codex_7d          review-pool meter
  anthropic_usage   the live Claude plan meter (`anthropic_usage.py`)

Every key marked `required: true` needs a fresh sample, even if the
stamp claims no meters. A missing, null or normalized blank required
reading fails the write. Extra readings are fine.

Required and undeclared claims must match a fresh sample. Comparison
ignores case, whitespace and a trailing `%`, so `0` and `0%` match
each other but not `23%`.

Only keys declared `required: false` are advisory. A missing, blank
or differing advisory reading never blocks the write. Report unconfirmed
claims in `MeterCheckResult.advisory` on both PASS and FAIL.

The supplied declaration supplies the ordered external keys and
required flags. Concrete public tuples retain their original types; source
order is retained and classification uses flags, not a positional slice.
Unknown stamp claims remain blocking unless explicitly declared advisory.
Invalid supplied source raises OSError on import; direct CLI syntax/help is
parsed before its source failure, which precedes caller JSON I/O.
"""

from __future__ import annotations

import importlib.util
import json
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

_overrides_spec = importlib.util.spec_from_file_location(
    "step9_overrides", Path(__file__).resolve().parent.parent / "_lib" / "overrides.py"
)
overrides = importlib.util.module_from_spec(_overrides_spec)
sys.modules[_overrides_spec.name] = overrides
_overrides_spec.loader.exec_module(overrides)


class _DeclarationError(OSError):
    def __init__(self, reason: str):
        super().__init__("invalid close-paths-meter declaration")
        self.reason = reason


def _declaration_helper():
    """Load only the physical lanes helper, without a module registry."""
    parent = Path(__file__).resolve().parents[2] / "scripts" / "lanes"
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
    # Preserve source order and concrete public tuples. Every stamp claim,
    # including an unknown key, is still checked below.
    METER_KEYS: tuple[str, ...] = tuple(key for _, key, _ in _declaration[1])
    REQUIRED_LIVE_METER_KEYS: tuple[str, ...] = tuple(
        key for _, key, required in _declaration[1] if required
    )
    ADVISORY_METER_KEYS: tuple[str, ...] = tuple(
        key for _, key, required in _declaration[1] if not required
    )
except _DeclarationError as exc:
    if __name__ != "__main__":
        raise
    _declaration_error = exc


@dataclass(frozen=True)
class MeterCheckResult:
    """The check's verdict. `message` is None iff there is no BLOCKING
    violation (a required-key omission/blank, an unresampled or mismatched
    required stamp claim) — `passed` is True iff `message` is None.
    `advisory` carries the same kind of note for the keys in
    ADVISORY_METER_KEYS as declared in `close-paths-meter.json`; it is populated
    independently of `passed` and never turns a PASS into a FAIL."""

    passed: bool
    message: str | None = None
    advisory: str | None = None


def normalize_meter_value(value: object) -> str:
    """Canonical form for a meter reading: stripped, lowercased, trailing
    `%` dropped, numbers stringified without a trailing `.0`. None and
    empty stringify to `""`."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        as_int = int(value)
        return str(as_int) if as_int == value else str(value)
    token = str(value).strip().lower()
    token = "".join(token.split())
    if token.endswith("%"):
        token = token[:-1]
    return token


def check_step9_meter_resample(
    stamp: dict[str, object],
    step9: dict[str, object],
) -> MeterCheckResult:
    """Compare every meter the drafted stamp claims against the final
    pre-write resample. The declaration determines which keys require
    readings. Only declared advisory claims can go unconfirmed without
    failing the write.

    `step9` must contain every key in `REQUIRED_LIVE_METER_KEYS` with a
    nonblank normalized value. Omitting one — or supplying null, an empty
    string, or whitespace — FAILs the write even when `stamp` does not claim
    it. That is the missing-sample class: a close that never obtained a
    mandatory meter value cannot PASS by simply leaving it off the stamp.

    Empty `stamp` is then a pass only if the required samples are complete —
    a stamp that names no meter has nothing this rail can contradict, the
    same no-claim pass `pr_count_autodiff` keeps, but it does not excuse an
    incomplete required sample.

    For every key in `stamp`:
      - a REQUIRED_LIVE_METER_KEYS entry missing from `step9` → FAIL
        (claimed a meter the final guard did not resample — the
        carried-earlier class, including a key the close forgot to
        resample).
      - a REQUIRED_LIVE_METER_KEYS entry present but normalized value
        differs → FAIL (stamped an earlier reading; #280's build-pool 0% vs 23%
        at write).
      - an ADVISORY_METER_KEYS entry missing from `step9` or differing
        after normalization → reported in `.advisory`, never a FAIL.
      - an undeclared key missing from `step9` or differing → FAIL.

    Extra `step9` keys not in `stamp` are ignored — resampling more than the
    stamp claims is fine. Comparison is on the normalized value, not the raw
    token, so `23%` and `23` match.
    """
    violations: list[str] = []
    advisories: list[str] = []
    missing_required = [
        key
        for key in REQUIRED_LIVE_METER_KEYS
        if key not in step9 or not normalize_meter_value(step9[key])
    ]
    if missing_required:
        violations.append(
            "Final meter sample omitted required key(s) or has blank value(s): "
            f"{', '.join(missing_required)} — failing the write"
        )

    for key, stamped_raw in stamp.items():
        advisory_only = key in ADVISORY_METER_KEYS
        if key not in step9:
            note = (
                f"Final meter mismatch: stamp claims {key}={stamped_raw!r} "
                "but the final guard did not resample it"
            )
            if advisory_only:
                advisories.append(f"{note} — advisory only, not blocking the write")
            else:
                violations.append(f"{note} — failing the write")
            continue
        stamped_norm = normalize_meter_value(stamped_raw)
        sampled_norm = normalize_meter_value(step9[key])
        if stamped_norm != sampled_norm:
            note = (
                f"Final meter mismatch: {key} stamp {stamped_raw!r} "
                f"(normalized {stamped_norm!r}) ≠ final sample "
                f"{step9[key]!r} (normalized {sampled_norm!r})"
            )
            if advisory_only:
                advisories.append(f"{note} — advisory only, not blocking the write")
            else:
                violations.append(f"{note} — failing the write")

    message = "\n  ".join(violations) if violations else None
    advisory = "\n  ".join(advisories) if advisories else None
    return MeterCheckResult(not violations, message, advisory)


def _meters_from_json(payload: object) -> dict[str, object]:
    if not payload:
        return {}
    if not isinstance(payload, dict):
        raise ValueError("stamp/step9 must be a JSON object of meter key → value")
    return dict(payload)


def _main(argv: list[str] | None = None) -> int:
    """CLI entry point, wired the same way as `pr_head_sha_check.py`:
    reads a JSON object from stdin or a path argument —

        {"stamp": {"omp_usage", "grok_build", "codex_7d", "anthropic_usage", ...},
         "step9": {"omp_usage", "grok_build", "codex_7d", "anthropic_usage", ...}}

    — and runs `check_step9_meter_resample`, printing PASS/FAIL followed by
    any blocking message, then any advisory note. Unconfirmed advisory
    claims are reported on both PASS and FAIL without changing the verdict.
    Exit 0 on pass, 1 on fail. Never shells out to host usage,
    `anthropic_usage.py`, or a meter command; step 6's final pre-write
    resample is the caller's job.
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="step9_meter_resample.py",
        description=(
            "Final meter resample: every required key in close-paths-meter.json "
            "needs a fresh nonblank reading, even if unstamped. Required and "
            "undeclared claims must match. Declared advisory mismatches do not "
            "block the write."
        ),
    )
    parser.add_argument(
        "input_file",
        nargs="?",
        default="-",
        help=(
            "Path to a JSON file, or '-' (default) to read stdin — a JSON "
            "object {stamp: {meter: value}, step9: {meter: value}}."
        ),
    )
    args = parser.parse_args(argv)

    if _declaration_error is not None:
        print(f"FAIL\n  {_declaration_error}")
        return 1

    raw = sys.stdin.read() if args.input_file == "-" else Path(args.input_file).read_text()
    payload = json.loads(raw) if raw.strip() else {}
    stamp = _meters_from_json(payload.get("stamp") or {})
    step9 = _meters_from_json(payload.get("step9") or {})

    result = check_step9_meter_resample(stamp, step9)
    print("PASS" if result.passed else "FAIL")
    if result.message:
        print(f"  {result.message}")
    if result.advisory:
        print(f"  {result.advisory}")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(_main())
