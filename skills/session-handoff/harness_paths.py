#!/usr/bin/env python3
"""harness_paths.py — session-handoff's resolved-path set (CS4, D1).

WHY THIS EXISTS
----------------
`session-handoff/config.json` carried five absolute home-rooted literals
(`sot_path`, `calibration_sot`, `needs_you_path`, `model_routing_standard`,
`memory_index`) and SKILL.md's prose repeated them ~40 more times. CS4 sweeps
every one through the shared resolver (`skills/_lib/harness_root.py`, CS2):
the config keys now carry BARE filenames, and this module is the ONE place
they are joined onto `harness_root`'s subkeys — the mechanism both the seat
(via the CLI) and the rails that read a root path at runtime
(`headless_close.py push-gate`'s ADR read) resolve through. Delete this
module and that resolution reappears in every caller; keep it and it lives
here once (the module-deletion test, `orchestrate/references/
codebase-design.md`).

WHAT IS RESOLVED (and against which subkey)
--------------------------------------------
  sot_path                  roadmaps    the wave SoT (read + the only SoT write)
  calibration_sot           roadmaps    read-only; omitted when unset (gauge off)
  needs_you_path            roadmaps    the fourth write surface (BG3)
  model_routing_standard    standards   read-only, normative
  delegation_loop_standard  standards   read-only, normative
  trust_ladder_standard     standards   read-only, normative; the CLASSES, found by
                                        the ordered search (instance, then core)
  trust_grants_standard     standards   read-only, normative; this setup's rungs and
                                        grants, found by the same ordered search
  autonomy_adr              decisions   ADR 0020 — read by `headless_close.py`
  memory_index              (harness_root.memory_index — derived from root)
  report_dir                (printed by the CLI only) the close's report folder:
                                        `--report-dir`, else the merged settings
  harness_root / roadmaps / standards / decisions / topics — the root and
  its four subkey directories, printed so a seat can address
  `<topics>/README.md` or `<roadmaps>/last-stretch.md` without a literal.

WHAT IS DELIBERATELY NOT RESOLVED HERE
---------------------------------------
`handoff_mirror_index_path` (Q1, DEFAULTABLE — a Desktop path, not a root
path; kept absolute in config), `report_dir` (a local report path: absent
from `resolve_paths()`, added by the CLI's own print, last) and
adapter-owned question stores. Transport paths are not skill config keys.
These are delivery adapters (`delivery.py`, `harness_root.delivery`, default
`local`): when a target is absent the close skips it and says so on the
stamp; they never gate a close. `handoff_mirror_path` stays ABSENT from
`resolve_paths()`; call `handoff_mirror_path()` for the delivery adapter
(a mapping-shaped `harness_root.delivery` that names `handoff_mirror_path`
wins; otherwise the config key, then the packaged mirror default).

PRECEDENCE is the resolver's, restated nowhere else: env `HARNESS_ROOT` >
`config.json`'s `harness_root.root` > a pinned checkout carrying the root
marker; with none of these the resolver refuses;
each subkey `config.json`'s `harness_root.<subkey>` > `<root>/<subkey>`. A
key whose config value is already absolute or `~`-prefixed is returned
expanded and UNCHANGED (`resolve_relative`'s own "explicit beats derived").

IMPORT STRATEGY (CS2 D2, the load-by-explicit-path shape)
-----------------------------------------------------------
`install.sh` can expose either individual files or the whole skill
directory. `Path(__file__).resolve()` canonicalizes through either
back to the physical checkout, so `.parent.parent / "_lib" /
"harness_root.py"` finds the resolver with no extra wiring — never
`sys.path`, never `$PWD`. The module IS registered in `sys.modules` under a
skill-prefixed name before `exec_module` (the same three lines
`chart-wave/triage_wave.py::load_module` and `triage-ticket/triage_ticket.py`
use): on Python 3.14 the resolver's `@dataclass` resolves its string
annotations through `sys.modules[cls.__module__]`, and an unregistered
module crashes at import with `AttributeError: 'NoneType' object has no
attribute '__dict__'`. The resolver's own docstring snippet omits that
registration line — named in the CS4 PR body as a docstring fix for CS2.

CLI
---
    python3 harness_paths.py                 # every key, `key<TAB>path` per line
    python3 harness_paths.py sot_path        # ONE key → the bare path (for `$(...)`)
    python3 harness_paths.py --json          # the same set as one JSON object
    python3 harness_paths.py --config <path> # another skill-shaped config.json
    python3 harness_paths.py --init-root <path>  # create a minimal empty root at <path>
    python3 harness_paths.py --write         # close: require a usable report_dir

Exit 1 on an unknown key (named on stderr); exit 2 when neither `HARNESS_ROOT`
nor `harness_root.root` names a root — the resolver's `HarnessRootAbsent`
message (the one-line fix), or a named `StandardResolutionError` for a trust
standard that is missing or ambiguous, goes to stderr and NO path is printed, so a
caller never receives a guessed path. `--init-root` is the
only way this CLI creates a root; it refuses if the path exists and is
non-empty. `--write` requires a configured, creatable `report_dir`, otherwise
exit 3 `harness_paths_report_dir_unusable: <path>`. Without `--write` nothing
is created: a full or `--json` print leaves an unset, empty or uncreatable
`report_dir` out, names it in that same line on stderr and keeps its exit
code, while asking for the key `report_dir` exits 3. It never falls back to the
packaged folder. An absent SoT does not
block a close. `--report-only-if-sot-absent` is accepted and ignored with one
stderr line. Python 3 stdlib only; no network, no subprocess.

Mirror and printout fallbacks come from one supplied declaration, validated
in full at import. Explicit raw delivery config remains independent; the CLI
write requirement does not inherit the printout fallback. Invalid supply
raises OSError on import; the direct CLI parses first, then refuses before
config/root/write actions.
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any, Mapping, Optional, Union

HERE = Path(__file__).resolve().parent
SKILLS_DIR = HERE.parent
CONFIG_PATH = HERE / "config.json"

_spec = importlib.util.spec_from_file_location(
    "session_handoff_harness_root", SKILLS_DIR / "_lib" / "harness_root.py"
)
harness_root = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = harness_root
_spec.loader.exec_module(harness_root)
_overrides_spec = importlib.util.spec_from_file_location(
    "session_handoff_overrides", SKILLS_DIR / "_lib" / "overrides.py"
)
overrides = importlib.util.module_from_spec(_overrides_spec)
sys.modules[_overrides_spec.name] = overrides
_overrides_spec.loader.exec_module(overrides)


class _DeclarationError(OSError):
    def __init__(self, reason: str):
        super().__init__("invalid close-paths-meter declaration")
        self.reason = reason


def _declaration_helper():
    """Fresh physical source load, never an ambient module or profile."""
    parent = HERE.parent.parent / "scripts" / "lanes"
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
except _DeclarationError as exc:
    if __name__ != "__main__":
        raise
    _declaration_error = exc


#: The config keys D1 governs for this skill, each with the subkey it is
#: joined onto. Order is the print order.
SUBKEY_FOR_KEY: dict[str, str] = {
    "sot_path": "roadmaps",
    "calibration_sot": "roadmaps",
    "needs_you_path": "roadmaps",
    "model_routing_standard": "standards",
    "delegation_loop_standard": "standards",
    "trust_ladder_standard": "standards",
    "trust_grants_standard": "standards",
    "autonomy_adr": "decisions",
}

#: The keys that name a standard found by `harness_root.resolve_standard`
#: (instance directory, then the core folder; a name in both is refused unless
#: the instance declares `standards_override`) instead of a plain join onto the
#: instance `standards` subkey. Every other key resolves as before.
ORDERED_STANDARD_KEYS: frozenset[str] = frozenset(
    {"trust_ladder_standard", "trust_grants_standard"}
)

#: The root and its four subkey directories, printed before the keys.
ROOT_KEYS: tuple[str, ...] = ("harness_root", "roadmaps", "standards", "decisions", "topics")

PRINT_ORDER: tuple[str, ...] = ROOT_KEYS + tuple(SUBKEY_FOR_KEY) + ("memory_index",)

#: Empty SoT written by `--init-root`: registry stub only, no session ledger.
EMPTY_WAVE_CURRENT = (
    "# Wave SoT\n"
    "\n"
    "## 0. State notes\n"
    "\n"
    "### Active waves\n"
    "\n"
    "| stem | status | opened | last stamp | merge target |\n"
    "| --- | --- | --- | --- | --- |\n"
)

#: Empty scratchpad written by `--init-root`: section headers, no entries.
EMPTY_NEEDS_YOU = (
    "# NEEDS-YOU\n"
    "\n"
    "## Open asks\n"
    "\n"
    "## Held by Andrew\n"
    "\n"
    "## Carried, informational\n"
    "\n"
    "## Resolved\n"
)


def _load_config(config_path_or_dict: Union[str, Path, Mapping[str, Any], None]) -> Mapping[str, Any]:
    if isinstance(config_path_or_dict, Mapping):
        return config_path_or_dict
    path = CONFIG_PATH if config_path_or_dict is None else Path(config_path_or_dict)
    try:
        defaults = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        defaults = {}
    return overrides.load_skill_overrides("session-handoff", defaults)


def _is_explicit_path(value: str) -> bool:
    """An absolute or `~` value is an explicit path and is never searched for."""
    return value.startswith("~") or Path(value).is_absolute()


def resolve_paths_with_refusals(
    config_path_or_dict: Union[str, Path, Mapping[str, Any], None] = None,
    *,
    require_root: bool = False,
) -> tuple[dict[str, Path], dict[str, Any]]:
    """The resolved-path set plus the trust-standard refusals, keyed by config key.

    A trust key (`ORDERED_STANDARD_KEYS`) is found by
    `harness_root.resolve_standard`; when that refuses (absent from both
    places, or present in both without a declared override) the key is left out
    of the path set and its `harness_root.StandardResolutionError` (which names
    the standard and both searched paths) is returned beside it, so a caller
    that does not read the key keeps working and a caller that does read it
    can raise the refusal verbatim.
    """
    config = _load_config(config_path_or_dict)
    paths = harness_root.resolve(config, require_root=require_root)
    out: dict[str, Path] = {
        "harness_root": paths.root,
        "roadmaps": paths.roadmaps,
        "standards": paths.standards,
        "decisions": paths.decisions,
        "topics": paths.topics,
    }
    refusals: dict[str, Any] = {}
    for key, subkey in SUBKEY_FOR_KEY.items():
        value = config.get(key)
        if not value:
            continue
        if key in ORDERED_STANDARD_KEYS and not _is_explicit_path(str(value)):
            try:
                out[key] = harness_root.resolve_standard(paths, str(value))
            except harness_root.StandardResolutionError as exc:
                refusals[key] = exc
            continue
        out[key] = harness_root.resolve_relative(paths, subkey, str(value))
    out["memory_index"] = paths.memory_index
    return out, refusals


def resolve_paths(
    config_path_or_dict: Union[str, Path, Mapping[str, Any], None] = None,
    *,
    require_root: bool = False,
    strict_standards: bool = False,
) -> dict[str, Path]:
    """S1: the resolved-path set. `None` reads this skill's own `config.json`.

    A root-scoped key that is missing or `null` in the config is OMITTED (never
    guessed) — `calibration_sot` is documented as unsettable to run the gauge
    off. Keys D1 does not govern are never present in the result (S2).

    With no root named anywhere the resolver raises
    `harness_root.HarnessRootAbsent`; `require_root` is passed through and
    changes nothing.

    The two trust keys are found through `harness_root.resolve_standard`
    (instance, then core; a name in both is refused). When one refuses it is
    absent from the result so that callers who never read it (the ADR read, the
    meter board) are unaffected; `strict_standards=True` raises the refusal
    instead, and the CLI always does for a key it is asked to print.
    """
    out, refusals = resolve_paths_with_refusals(
        config_path_or_dict, require_root=require_root
    )
    if strict_standards and refusals:
        raise next(iter(refusals.values()))
    return out


def handoff_mirror_path(
    config_path_or_dict: Union[str, Path, Mapping[str, Any], None] = None,
    *,
    require_root: bool = False,
) -> Path:
    """The desktop-mirror directory, resolved through the delivery adapter.

    Absent from `resolve_paths()`. A mapping-shaped `harness_root.delivery`
    that names `handoff_mirror_path` wins (relative values join onto the
    resolved root). Otherwise the config key, then the packaged mirror default.
    """
    config = _load_config(config_path_or_dict)
    paths = harness_root.resolve(config, require_root=require_root)
    named = None
    delivery = paths.delivery
    if isinstance(delivery, Mapping):
        raw = delivery.get("handoff_mirror_path")
        if raw:
            named = str(raw)
    if named:
        expanded = Path(named).expanduser()
        if expanded.is_absolute():
            return expanded
        return paths.root / named
    fallback = config.get("handoff_mirror_path") or _declaration[0][0]
    return Path(str(fallback)).expanduser()


def init_root(
    target: Union[str, Path],
    config_path_or_dict: Union[str, Path, Mapping[str, Any], None] = None,
) -> Path:
    """Create a minimal empty root at `target`. Uses `harness_root.SUBKEYS`
    for the directory names and the same path resolution the reader uses for
    the SoT / scratchpad files, so a config that overrides a subkey places
    those files where `resolve_paths()` will look. Raises `FileExistsError`
    if `target` exists and is not an empty directory. Does not consult
    `HARNESS_ROOT` — the path is the one the caller passed.
    """
    path = Path(target).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    if path.exists():
        if not path.is_dir():
            raise FileExistsError(f"{path} exists and is not a directory")
        if any(path.iterdir()):
            raise FileExistsError(f"{path} exists and is not empty")
    else:
        path.mkdir(parents=True)
    for name in harness_root.SUBKEYS:
        (path / name).mkdir(exist_ok=True)
    config = _load_config(config_path_or_dict)
    merged: dict[str, Any] = dict(config)
    hr = merged.get("harness_root")
    hr_dict: dict[str, Any] = dict(hr) if isinstance(hr, Mapping) else {}
    hr_dict["root"] = str(path)
    merged["harness_root"] = hr_dict
    saved = os.environ.pop("HARNESS_ROOT", None)
    try:
        resolved = resolve_paths(merged, require_root=True)
    finally:
        if saved is not None:
            os.environ["HARNESS_ROOT"] = saved
    sot_path = resolved.get("sot_path") or (resolved["roadmaps"] / "wave-current.md")
    needs_path = resolved.get("needs_you_path") or (resolved["roadmaps"] / "needs-you.md")
    sot_path.parent.mkdir(parents=True, exist_ok=True)
    needs_path.parent.mkdir(parents=True, exist_ok=True)
    sot_path.write_text(EMPTY_WAVE_CURRENT, encoding="utf-8")
    needs_path.write_text(EMPTY_NEEDS_YOU, encoding="utf-8")
    return path


def _printout(
    resolved: Mapping[str, Path],
    *,
    config_path_or_dict: Union[str, Path, Mapping[str, Any], None],
    report_dir: Optional[str],
) -> int:
    """Write the no-SoT printout to `report_dir` and print one line. Never
    stamps the SoT, never writes a mirror, never registers a continuation.
    The file is `<date>-<HHMMSS>-printout.md`; an existing name is skipped
    rather than overwritten.
    """
    from datetime import datetime

    sot = resolved.get("sot_path")
    sot_display = str(sot) if sot is not None else "(unset)"
    line = f"printout: no SoT at {sot_display} — report written, not a close"
    if report_dir:
        dest_root = Path(report_dir).expanduser()
    else:
        raw = _load_config(config_path_or_dict).get("report_dir")
        dest_root = Path(str(raw or _declaration[0][1])).expanduser()
    dest_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    n = 1
    while True:
        name = f"{stamp}-printout.md" if n == 1 else f"{stamp}-printout-{n}.md"
        dest = dest_root / name
        try:
            dest.touch(exist_ok=False)
        except FileExistsError:
            n += 1
            continue
        dest.write_text(line + "\n", encoding="utf-8")
        break
    print(line)
    return 0


#: What an unusable report folder raises: a lookup or `mkdir` that fails, `~name`
#: with no such user, and a value no path can hold (a NUL character).
_REPORT_DIR_ERRORS = (OSError, RuntimeError, ValueError)


def _usable_report_dir(raw: Any) -> Path:
    """The report folder `raw` names, `~` expanded; raises when it is unset,
    empty or could not be created. It only looks: `--write` alone creates.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise OSError("report_dir unset")
    path = Path(raw).expanduser()
    if os.path.isdir(path):
        return path
    for place in (path, *path.parents):
        try:
            os.lstat(place)
        except FileNotFoundError:
            continue
        # The nearest entry that is there: `mkdir` needs a folder it can write in.
        if os.path.isdir(place) and os.access(place, os.W_OK | os.X_OK):
            return path
        break
    raise OSError("report_dir cannot be created")


def _main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="harness_paths.py",
        description="Print session-handoff's resolved harness_root path set (CS4, D1).",
    )
    parser.add_argument("keys", nargs="*", help="keys to print (default: every key)")
    parser.add_argument("--config", default=None, help="config.json to resolve (default: this skill's)")
    parser.add_argument("--json", action="store_true", help="emit one JSON object instead of key<TAB>path lines")
    parser.add_argument(
        "--require-root",
        action="store_true",
        help="accepted for compatibility; this CLI always refuses when no root is named",
    )
    parser.add_argument(
        "--init-root",
        metavar="PATH",
        default=None,
        help="create a minimal empty root at PATH and exit (refuses if PATH exists and is not empty)",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="close: require a configured, creatable report directory",
    )
    parser.add_argument(
        "--report-only-if-sot-absent",
        action="store_true",
        help="accepted and ignored; closes no longer require a SoT",
    )
    parser.add_argument(
        "--report-dir",
        default=None,
        help="close report directory (default: config report_dir)",
    )
    args = parser.parse_args(argv)

    if args.report_only_if_sot_absent:
        print("harness_paths: --report-only-if-sot-absent is ignored (SOT-RETIRE1b)",
              file=sys.stderr)

    if _declaration_error is not None:
        print(f"harness_paths: {_declaration_error}", file=sys.stderr)
        return 2

    if args.init_root:
        try:
            init_root(args.init_root, args.config)
        except OSError as exc:
            print(f"harness_paths: {exc}", file=sys.stderr)
            return 2
        return 0

    try:
        resolved, refusals = resolve_paths_with_refusals(args.config, require_root=True)
    except harness_root.HarnessRootAbsent as exc:
        print(f"harness_paths: {exc}", file=sys.stderr)
        return 2

    raw = args.report_dir or _load_config(args.config).get("report_dir")
    unusable = f"harness_paths_report_dir_unusable: {raw or '(unset)'}"
    if args.write:
        try:
            if not raw or not str(raw).strip():
                raise OSError("report_dir unset")
            Path(str(raw)).expanduser().mkdir(parents=True, exist_ok=True)
        except _REPORT_DIR_ERRORS:
            print(unusable, file=sys.stderr)
            return 3
    try:
        resolved["report_dir"] = _usable_report_dir(raw)
    except _REPORT_DIR_ERRORS:
        pass  # Left out of the print; the reason is given below.

    ordered = [k for k in (*PRINT_ORDER, "report_dir") if k in resolved]

    wanted = args.keys or ordered
    refused = [k for k in (wanted if args.keys else refusals) if k in refusals]
    if refused:
        for k in refused:
            print(f"harness_paths: {refusals[k]}", file=sys.stderr)
        return 2
    unknown = [k for k in wanted if k not in resolved and k != "report_dir"]
    if unknown:
        print(f"harness_paths: unknown key(s): {', '.join(unknown)}", file=sys.stderr)
        print(f"  known: {', '.join(ordered)}", file=sys.stderr)
        return 1
    if "report_dir" not in resolved and (not args.keys or "report_dir" in args.keys):
        print(unusable, file=sys.stderr)
        if args.keys:
            return 3

    if args.json:
        print(json.dumps({k: str(resolved[k]) for k in wanted}, indent=2))
        return 0
    if len(args.keys) == 1:
        print(str(resolved[args.keys[0]]))
        return 0
    for k in wanted:
        print(f"{k}\t{resolved[k]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
