#!/usr/bin/env python3
"""Fail-closed pre-spawn check for the managed destructive hook.

For ``--harness claude`` the harness-core ``rails`` plugin's destructive
guard satisfies the check too, when it is enabled, installed and wired by the
plugin's own hooks.json (``references/codex-exec-form.md``). With
``--harness claude``, ``disableAllHooks`` in user, project or local settings
refuses whichever guard would have passed. Where the checker cannot model what
Claude Code does (the session's project root, a relocated plugin folder, a
hook entry Claude Code would not load) it refuses rather than guesses.

For ``--harness omp`` the check takes guard entry G of the pinned
second-family engine in place of the settings.json wiring, which that runtime
never reads. G is data only: the hook module and policy-engine paths, their
sha256 digests and the load proof (``_guard_hooks``). This file owns every
read, compare and argv check, and reports ready only when every check in
``GUARD_REQUIRED_CHECKS`` recorded a pass for every hook the calling path
requires (``_omp_hook_failures``). No content of G, and no absent or empty G,
can reduce what is checked: a G that does not parse refuses.

``confinement-evidence/1`` is a seven-field record plus one ADDITIVE OPTIONAL
eighth field: ``schema``, ``harness``, ``principal``, ``probe``, ``result``,
``checked_at``, ``details``, and optionally ``layer2``. Consumers refuse
missing required keys or any extra key other than ``layer2``; records minted
before ``layer2`` existed keep validating unchanged.

Per E4 (A) (``references/codex-exec-form.md``), the OS-identity
``sh -c {command}`` template is ruled sufficient for every harness (``claude``,
``omp``, ``codex``): the confinement boundary is the unattended OS principal,
not the harness binary.

``layer2`` records the independently-ruled OS-level confinement layer for the
harness process itself: codex is Seatbelt-native (``-s workspace-write``);
claude is ``@anthropic-ai/sandbox-runtime``-native, PASS only once CONFIRMED
on for the seat form used; omp has no catalogued native sandbox and reads
``GAP`` until a wrapping layer (CX22) lands.
"""

from __future__ import annotations

import argparse
import datetime as dt
import errno
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

APPLIED = "~" + "/.claude/hooks/destructive-command-guard.sh"
SETTINGS = "~" + "/.claude/settings.json"
# Guard entry G of the pinned second-family engine (``scripts/lane_engine.py``).
# G is data only. It has its own exact-key reader (``_guard_hooks``) and does
# not go through ``engine_call``, which demands an ``implementation`` key. The
# pin is verified again on every read. Grammar, with every key required and no
# other key allowed:
#   {"version": 1, "hooks": {<hook name>: {
#       "module": <path>, "module_sha256": <64 lowercase hex>,
#       "policy_engine": <path>, "policy_engine_sha256": <64 lowercase hex>,
#       "load_proof": {"kind": "argv-flag", "flag": <the checker's flag>}}}}
# A path is absolute, or home-relative in the one leading ``~/`` form, which is
# the only form expanded; its segments match [A-Za-z0-9._-]+ and are never
# ``.`` or ``..``. Nothing else is resolved. G's flag must be byte-equal to
# the one hook-loading flag the verified policy holds for the calling harness;
# any other value, or a harness with no flag there, refuses. G's flag is not
# kept after that check: the argv scan uses the policy's flag, never G's.
LANE_ENGINE = Path(__file__).resolve().parents[2] / "scripts" / "lane_engine.py"
GUARD_ENTRY = "G"
GUARD_INVALID = "managed_hook_omp_guard_invalid"
GUARD_KEYS = frozenset({"version", "hooks"})
GUARD_HOOK_KEYS = frozenset(
    {"module", "module_sha256", "policy_engine", "policy_engine_sha256", "load_proof"}
)
GUARD_PATH_PATTERN = re.compile(r"(?:~/|/)[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*")
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
# The load-proof kinds this file can check, each with its exact keys. A runtime
# that registers hooks by config has no kind here, so it cannot be expressed
# and refuses.
ARGV_FLAG = "argv-flag"
LOAD_PROOF_KINDS = {ARGV_FLAG: frozenset({"kind", "flag"})}
# The hook names this file owns, each with the file name of the policy engine
# its module runs from the module's own folder. G must name exactly these.
DESTRUCTIVE_HOOK = "destructive-command-guard"
GUARD_ENGINE_NAMES = {DESTRUCTIVE_HOOK: "destructive-command-guard.sh"}
# Compatibility names are data at the same immutable revision as this
# checker. The closed mode table never comes from entry G. The policy names no
# machine's file layout: the deployment source is the --source argument or,
# without it, the path in the local setting below.
POLICY_PATH = Path(__file__).absolute().parents[2] / "scripts" / "managed_hook_policy.json"
POLICY_PIN = Path("/Library/Application Support/harness-core/toolkit.commit")
# The local setting, beside the pin and read under the same trust rules
# (``_root_owned_read``), is the one input other than --source that names this
# machine's deployment source. The owner provisions it; nothing here writes
# it. Grammar: exactly one line ending in one LF, holding an absolute path or
# one in the leading ``~/`` form that matches ``GUARD_PATH_PATTERN``, with no
# ``.`` or ``..`` segment. An untrusted or malformed setting refuses by name.
# An absent one (the file or a folder above it does not exist) is a recorded
# failure that only a passing rails guard can clear, and otherwise refuses
# by name. Nothing falls back to a built-in path.
SOURCE_SETTING = Path("/Library/Application Support/harness-core/managed-hook.source")
SOURCE_SETTING_PREFIX = "managed_hook_source_setting"
SOURCE_SETTING_MALFORMED = "managed_hook_source_setting_malformed"
SOURCE_SETTING_ABSENT = "managed_hook_source_setting_absent"
POLICY_UNVERIFIED = "managed_hook_policy_unverified"
POLICY_INVALID = "managed_hook_policy_invalid"
POLICY_ABSENT = "managed_hook_policy_absent"
PRIVATE_MODE = "private-or-plugin"
MODULE_MODE = "pinned-module"
# The hooks this prerequisite path requires. Never derived by iterating G.
OMP_REQUIRED_HOOKS = (DESTRUCTIVE_HOOK,)
# Each required hook is ready only when every one of these recorded a pass.
GUARD_FILE_REQUIREMENTS = (
    "policy_engine_regular",
    "policy_engine_executable",
    "module_regular",
    "module_digest",
    "policy_engine_digest",
)
GUARD_REQUIRED_CHECKS = (*GUARD_FILE_REQUIREMENTS, "argv_load")
# The harness-core ``rails`` plugin ships the destructive guard as a plugin
# hook. Claude Code registers it from the plugin's own hooks.json, not from
# settings.json, so the claude check also accepts that install (see
# ``_rails_guard_failure``).
PLUGINS_DIR = "~" + "/.claude/plugins"
INSTALLED_PLUGINS = "~" + "/.claude/plugins/installed_plugins.json"
RAILS_PLUGIN_PATTERN = re.compile(r"rails@[^@\s]+")
RAILS_GUARD = "hooks/destructive-command-guard.sh"
RAILS_HOOKS = "hooks/hooks.json"
RAILS_GUARD_REFERENCE = "${CLAUDE_PLUGIN_ROOT}/" + RAILS_GUARD
RAILS_ENV_NAME_PATTERN = re.compile(r"[A-Z_][A-Z0-9_]*")
RAILS_BASH_FLAGS = frozenset({"--noprofile", "--norc", "-p"})
# The interpreter form must stop bash running a startup file before the
# guard: a non-interactive bash sources BASH_ENV (and, in POSIX mode, ENV)
# first, so the env prefix must unset both and bash must run privileged
# (-p), which also skips those files.
RAILS_REQUIRED_UNSETS = frozenset({"BASH_ENV", "ENV"})
RAILS_REQUIRED_BASH_FLAG = "-p"
# The guard's hooks.json entry may carry only these keys, and ``onFailure``
# must be ``"block"``: ``if`` narrows the calls it runs on, ``async`` stops it
# blocking, and without ``onFailure: "block"`` a hook that fails or times out
# lets the call through. Its matcher group may carry only ``matcher`` and
# ``hooks``.
RAILS_HOOK_KEYS = frozenset({"type", "command", "args", "timeout", "statusMessage", "onFailure"})
RAILS_GROUP_KEYS = frozenset({"matcher", "hooks"})
# Session-environment refusals for ``--harness claude``, checked whichever
# guard would pass, and before either (https://code.claude.com/docs/en/env-vars).
# A name refuses when it is present, whatever its value. ``CLAUDE_CONFIG_DIR``
# moves the user settings and plugins this checker reads from the home
# folder's ``.claude``; ``CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`` removes
# ``CLAUDE_CONFIG_DIR`` from Bash commands, so the checker could not see it.
CONFIG_LOCATION_ENV = (
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB",
)
# ``CLAUDE_CODE_SAFE_MODE`` loads no hooks or plugins, and
# ``CLAUDE_CODE_SIMPLE`` is the same as ``--bare``: neither guard runs.
HOOKS_OFF_ENV = (
    "CLAUDE_CODE_SAFE_MODE",
    "CLAUDE_CODE_SIMPLE",
)
# Claude Code's documented plugin-location variables. Each moves where Claude
# Code keeps or finds installed plugins, which this checker does not follow,
# so with rails in play either set refuses rather than read the default
# folder. Neither can drop a hook wired in settings, so the private guard
# path does not read them.
PLUGIN_LOCATION_ENV = (
    "CLAUDE_CODE_PLUGIN_CACHE_DIR",
    "CLAUDE_CODE_PLUGIN_SEED_DIR",
)
# Session-only plugins, loaded as ``--plugin-dir`` loads them. One whose
# manifest name matches an installed plugin's replaces it silently
# (https://code.claude.com/docs/en/plugins/loading.md, Name conflicts), so
# each entry must be a plugin folder whose manifest names another plugin.
PLUGIN_DIRS_ENV = "CLAUDE_CODE_PLUGIN_DIRS"
PLUGIN_MANIFEST = ".claude-plugin/plugin.json"
# Claude Code exports this to hook commands as the session's project root
# (https://code.claude.com/docs/en/hooks). Its docs do not say Bash tool
# commands receive it, so the checker reads its folder in addition to the
# current directory's, never instead of it.
PROJECT_DIR_ENV = "CLAUDE_PROJECT_DIR"
# Project and local settings. Claude Code applies them at the session's
# project root and merges them over user settings, so either can switch rails
# off for the session or set ``disableAllHooks``. The checker cannot see that
# root, so it reads these files in ``--project-dir`` and every folder above it,
# or, without that flag, in the current directory, ``CLAUDE_PROJECT_DIR`` and
# every folder above each. Each pair is the refusal prefix and the path under
# a folder.
PROJECT_SETTINGS_FILES = (
    ("managed_hook_rails_project_settings", ".claude/settings.json"),
    ("managed_hook_rails_local_settings", ".claude/settings.local.json"),
)
LAYER1_EVIDENCE = "~" + "/.claude/logs/portfolio" + "-health/layer1-evidence.json"
DEFAULT_CONFINEMENT_EVIDENCE = "/opt/unattended-seat/logs/confinement-evidence.jsonl"
ELECTED_TIMEOUT = 10
ELECTED_STATUS_MESSAGE = "Checking destructive command guardrails..."
# Attended-override default when ``--sot`` or ``--sot-root`` is absent.
# An unset, empty, or still-relative value refuses; explicit flags win.
HARNESS_ROOT_ENV = "HARNESS_ROOT"
SOT_DEFAULT_RELATIVE = ("roadmaps", "wave-current.md")

OVERRIDABLE = frozenset(
    {
        "managed_hook_source_absent",
        "managed_hook_absent",
        "managed_hook_settings_absent",
        "managed_hook_unwired",
        "managed_hook_omp_adapter_absent",
    }
)
TOKEN_PATTERN = re.compile(r"[0-9a-f]{16,}")
ROW_PATTERN = re.compile(r"[A-Z][A-Z0-9-]*")
STAMP_PATTERN = re.compile(
    r"attended-override:\s+"
    r"token=(?P<token>[0-9a-f]{16,})\s+"
    r"sitting=#(?P<sitting>[0-9]+)\s+"
    r"director=(?P<director>[^\s=]+)\s+"
    r"rows=(?P<rows>[A-Z][A-Z0-9-]*(?:,[A-Z][A-Z0-9-]*)*)\s+"
    r"covers=(?P<covers>[a-z][a-z0-9_]*(?:,[a-z][a-z0-9_]*)*)\s+"
    r"expires=(?P<expires>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)"
)
UTC_TIMESTAMP_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
EVIDENCE_MAX_AGE = dt.timedelta(hours=48)


class Refusal(Exception):
    """A named, expected prerequisite refusal."""


class AttendedOverride(NamedTuple):
    line: str
    token: str
    sitting: str
    director: str
    rows: tuple[str, ...]
    covers: tuple[str, ...]
    expires_text: str
    expires: dt.datetime


def _parse_utc(value: str) -> dt.datetime:
    try:
        parsed = dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise Refusal("attended_override_malformed") from None
    return parsed.replace(tzinfo=dt.timezone.utc)


def _parse_stamp(line: str) -> AttendedOverride:
    match = STAMP_PATTERN.fullmatch(line)
    if match is None:
        raise Refusal("attended_override_malformed")
    rows = tuple(match.group("rows").split(","))
    covers = tuple(match.group("covers").split(","))
    if len(rows) != len(set(rows)) or len(covers) != len(set(covers)):
        raise Refusal("attended_override_malformed")
    return AttendedOverride(
        line=line,
        token=match.group("token"),
        sitting=match.group("sitting"),
        director=match.group("director"),
        rows=rows,
        covers=covers,
        expires_text=match.group("expires"),
        expires=_parse_utc(match.group("expires")),
    )


def _default_sot_and_root() -> tuple[Path, Path]:
    text = os.environ.get(HARNESS_ROOT_ENV, "")
    root = Path(text).expanduser()
    if text == "" or not root.is_absolute():
        raise Refusal("no root configured")
    return root.joinpath(*SOT_DEFAULT_RELATIVE), root


def _git_head_text(sot: Path, sot_root: Path) -> tuple[str, bool]:
    root = Path(os.path.realpath(sot_root))
    try:
        top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise Refusal("attended_override_unstamped") from None
    if Path(os.path.realpath(top)) != root:
        raise Refusal("attended_override_sot_repo_mismatch")

    resolved_sot = Path(os.path.realpath(sot))
    try:
        relative_path = resolved_sot.relative_to(root)
    except ValueError:
        raise Refusal("attended_override_sot_outside_root") from None
    if relative_path == Path("."):
        raise Refusal("attended_override_sot_outside_root")

    directory = root
    for component in relative_path.parts[:-1]:
        directory /= component
        if os.path.lexists(directory / ".git"):
            raise Refusal("attended_override_sot_repo_ambiguous")

    relative = relative_path.as_posix()
    try:
        sha = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
        head = subprocess.run(
            ["git", "-C", str(root), "show", f"{sha}:{relative}"],
            check=True,
            capture_output=True,
            timeout=10,
        ).stdout
        dirty = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--", f":(top){relative}"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout != ""
    except (OSError, subprocess.SubprocessError):
        raise Refusal("attended_override_unstamped") from None
    return head.decode("utf-8"), dirty


def _stamped_override(sot: Path, sot_root: Path, token: str) -> AttendedOverride:
    if TOKEN_PATTERN.fullmatch(token) is None:
        raise Refusal("attended_override_malformed")
    head, dirty = _git_head_text(sot, sot_root)
    candidates: list[AttendedOverride] = []
    for line in head.splitlines():
        if not line.startswith("attended-override:"):
            continue
        stamp = _parse_stamp(line)
        if stamp.token == token:
            candidates.append(stamp)
    if not candidates:
        reason = "attended_override_unstamped" if dirty else "attended_override_unknown_token"
        raise Refusal(reason)
    if len(candidates) != 1:
        raise Refusal("attended_override_forged")
    return candidates[0]


def _process_rows(process_table_json: str | None) -> list[dict[str, object]]:
    if process_table_json is not None:
        value = _strict_json(process_table_json, "attended_override_malformed")
        if not isinstance(value, list):
            raise Refusal("attended_override_malformed")
        rows = value
    else:
        try:
            output = subprocess.run(
                ["ps", "-axo", "pid=,ppid=,tty=,command="],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
            rows = []
            for line in output.splitlines():
                fields = line.strip().split(None, 3)
                if len(fields) in {3, 4}:
                    rows.append(
                        {
                            "pid": int(fields[0]),
                            "ppid": int(fields[1]),
                            "tty": fields[2],
                            "command": fields[3] if len(fields) == 4 else "",
                        }
                    )
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Refusal("attended_override_no_harness_ancestor") from None
    if not all(
        isinstance(row, dict)
        and isinstance(row.get("tty"), str)
        and isinstance(row.get("command"), str)
        for row in rows
    ):
        raise Refusal("attended_override_malformed")

    pids: set[int] = set()
    for row in rows:
        pid = row.get("pid")
        ppid = row.get("ppid")
        if (
            not isinstance(pid, int)
            or isinstance(pid, bool)
            or pid <= 0
            or pid in pids
            or not isinstance(ppid, int)
            or isinstance(ppid, bool)
            or ppid < 0
        ):
            raise Refusal("attended_override_process_table_ambiguous")
        pids.add(pid)

    by_pid = {int(row["pid"]): row for row in rows}
    for start in pids:
        pid = start
        visited: set[int] = set()
        while pid in by_pid:
            if pid in visited:
                raise Refusal("attended_override_process_table_ambiguous")
            visited.add(pid)
            pid = int(by_pid[pid]["ppid"])
    return rows


_WRAPPER_BASENAMES = frozenset(
    {"env", "nice", "caffeinate", "nohup", "time", "timeout", "exec", "script"}
)


def _hides_harness(tokens: list[str], names: list[str]) -> bool:
    later = tokens[1:]
    if any("/" in token and os.path.basename(token) in names for token in later):
        return True
    if os.path.basename(tokens[0]) in _WRAPPER_BASENAMES:
        return any(token in names for token in later)
    return False


def _assert_attended(process_table_json: str | None) -> None:
    names = _managed_policy()["attended_basenames"]
    rows = _process_rows(process_table_json)
    by_pid = {int(row["pid"]): row for row in rows}
    pid = os.getppid()
    visited: set[int] = set()
    harness_row: dict[str, object] | None = None
    while pid > 0 and pid not in visited:
        visited.add(pid)
        row = by_pid.get(pid)
        if row is None:
            break
        tokens = str(row["command"]).split()
        if not tokens:
            raise Refusal("attended_override_process_table_ambiguous")
        if os.path.basename(tokens[0]) in names:
            harness_row = row
            break
        # A harness whose executable path contains whitespace (for example
        # `/Applications/Claude Code/claude -p …`) splits so that tokens[0] is
        # not the binary, and a wrapper such as `env FOO=1 claude -p …` hides
        # it behind tokens[0] too. Either way this row may itself be the
        # nearest harness, so refuse rather than walk past it to an older
        # interactive ancestor. A bare `claude`/`omp` argument on an ordinary
        # row (a shell's `-c "… --harness claude"`) is not a path fragment and
        # does not trip this.
        if _hides_harness(tokens, names):
            raise Refusal("attended_override_process_table_ambiguous")
        pid = int(row["ppid"])
    if harness_row is None:
        raise Refusal("attended_override_no_harness_ancestor")
    tty = str(harness_row["tty"])
    if tty in {"", "-", "?", "??"} or any(
        token in {"-p", "--print", "--output-format"}
        or token.startswith("--output-format=")
        for token in str(harness_row["command"]).split()
    ):
        raise Refusal("attended_override_headless")


def _authenticate_override(
    *,
    token: str,
    row: str,
    sot: Path,
    sot_root: Path,
    process_table_json: str | None,
    now_text: str | None,
) -> AttendedOverride:
    if ROW_PATTERN.fullmatch(row) is None:
        raise Refusal("attended_override_malformed")
    override = _stamped_override(sot, sot_root, token)
    if any(covered not in OVERRIDABLE for covered in override.covers):
        raise Refusal("attended_override_covers_forbidden")
    now = _parse_utc(now_text) if now_text is not None else dt.datetime.now(dt.timezone.utc)
    if override.expires <= now:
        raise Refusal("attended_override_expired")
    if override.expires > now + dt.timedelta(hours=24):
        raise Refusal("attended_override_expiry_too_long")
    if row not in override.rows:
        raise Refusal("attended_override_row_mismatch")
    _assert_attended(process_table_json)
    return override


def _assert_override_covers(override: AttendedOverride, reasons: tuple[str, ...]) -> None:
    for reason in reasons:
        if reason not in OVERRIDABLE:
            raise Refusal(reason)
    for reason in reasons:
        if reason not in override.covers:
            raise Refusal("attended_override_reason_mismatch")


def _strict_json(value: str | bytes, reason: str) -> object:
    def reject_constant(_value: str) -> None:
        raise ValueError

    try:
        return json.loads(value, parse_constant=reject_constant)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError):
        raise Refusal(reason) from None


def _can_execute(target: Path | int, info: os.stat_result) -> bool:
    """Check execution as the effective principal, including ACLs when supported."""
    if os.access in os.supports_effective_ids and (
        not isinstance(target, int) or os.access in os.supports_fd
    ):
        return os.access(target, os.X_OK, effective_ids=True)
    if info.st_uid == os.geteuid():
        bit = stat.S_IXUSR
    elif info.st_gid == os.getegid() or info.st_gid in os.getgroups():
        bit = stat.S_IXGRP
    else:
        bit = stat.S_IXOTH
    return bool(info.st_mode & bit)


def _read_regular(path: Path, prefix: str, *, executable: bool = False) -> bytes:
    """Read one stable regular file without following a final symlink."""
    try:
        before = path.lstat()
    except FileNotFoundError:
        raise Refusal(f"{prefix}_absent") from None
    except OSError:
        raise Refusal(f"{prefix}_stat_failed") from None

    if stat.S_ISLNK(before.st_mode):
        raise Refusal(f"{prefix}_symlink")
    if not stat.S_ISREG(before.st_mode):
        raise Refusal(f"{prefix}_not_regular")
    if executable and not _can_execute(path, before):
        raise Refusal(f"{prefix}_not_executable")

    if not hasattr(os, "O_NOFOLLOW"):
        raise Refusal(f"{prefix}_stat_failed")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        raise Refusal(f"{prefix}_race") from None
    except OSError as error:
        reason = f"{prefix}_symlink" if error.errno == errno.ELOOP else f"{prefix}_unreadable"
        raise Refusal(reason) from None

    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise Refusal(f"{prefix}_not_regular")
        if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
            raise Refusal(f"{prefix}_race")
        if executable and not _can_execute(descriptor, opened):
            raise Refusal(f"{prefix}_not_executable")
        chunks = []
        while chunk := os.read(descriptor, 64 * 1024):
            chunks.append(chunk)
        after = os.fstat(descriptor)
    except Refusal:
        raise
    except OSError:
        raise Refusal(f"{prefix}_unreadable") from None
    finally:
        try:
            os.close(descriptor)
        except OSError:
            raise Refusal(f"{prefix}_unreadable") from None

    stable_fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    if any(getattr(before, field) != getattr(after, field) for field in stable_fields):
        raise Refusal(f"{prefix}_race")
    try:
        final = path.lstat()
    except OSError:
        raise Refusal(f"{prefix}_race") from None
    if any(getattr(after, field) != getattr(final, field) for field in stable_fields):
        raise Refusal(f"{prefix}_race")
    return b"".join(chunks)


def _root_owned_read(path: Path, prefix: str) -> bytes:
    """Read one administrator-provisioned file, never a lane-owned one.

    The file and every folder above it must be root-owned, not symlinks, and
    neither group/world writable nor writable by this process. The policy pin
    and the local setting share this check. Provisioning is outside this tool.
    """
    for entry in (*reversed(path.parents), path):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            raise Refusal(f"{prefix}_absent") from None
        except OSError:
            raise Refusal(f"{prefix}_stat_failed") from None
        if stat.S_ISLNK(info.st_mode):
            raise Refusal(f"{prefix}_symlink")
        if info.st_uid != 0:
            raise Refusal(f"{prefix}_not_root_owned")
        if info.st_mode & 0o022:
            raise Refusal(f"{prefix}_writable")
        if os.access(entry, os.W_OK):
            raise Refusal(f"{prefix}_writable")
    return _read_regular(path, prefix)


def _policy_pin() -> bytes:
    """Read the administrator-provisioned anchor, never a lane-owned marker.

    The pin is one lowercase full SHA-1 commit id followed by LF, read under
    ``_root_owned_read``'s rules. Any failure there refuses as unverified.
    """
    try:
        data = _root_owned_read(POLICY_PIN, "managed_hook_policy_pin")
    except (OSError, Refusal):
        raise Refusal(POLICY_UNVERIFIED) from None
    if re.fullmatch(rb"[0-9a-f]{40}\n", data) is None:
        raise Refusal(POLICY_UNVERIFIED)
    return data


def _deployment_source() -> str:
    """This machine's deployment source, from the root-owned local setting.

    Read only when no --source is given, under the pin's trust rules, with
    the grammar ``SOURCE_SETTING`` states. Every refusal is named
    ``managed_hook_source_setting_*``; none falls back to another path.
    """
    data = _root_owned_read(SOURCE_SETTING, SOURCE_SETTING_PREFIX)
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise Refusal(SOURCE_SETTING_MALFORMED) from None
    if not text.endswith("\n"):
        raise Refusal(SOURCE_SETTING_MALFORMED)
    value = text[:-1]
    if GUARD_PATH_PATTERN.fullmatch(value) is None:
        raise Refusal(SOURCE_SETTING_MALFORMED)
    if any(segment in {".", ".."} for segment in value.split("/")):
        raise Refusal(SOURCE_SETTING_MALFORMED)
    return value


def _policy_object(root: Path, kind: str, oid: str) -> bytes:
    """Authenticate each object, including objects in a writable Git store."""
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    environment.update(
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
        GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
    )
    try:
        data = subprocess.run(
            ["git", "-C", str(root), "cat-file", kind, oid],
            env=environment, check=True, capture_output=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise Refusal(POLICY_UNVERIFIED) from None
    header = f"{kind} {len(data)}\0".encode("ascii")
    digest = hashlib.sha1(header)
    digest.update(data)
    if digest.hexdigest() != oid:
        raise Refusal(POLICY_UNVERIFIED)
    return data


def _policy_blob(root: Path, tree: str, parts: tuple[bytes, ...]) -> bytes:
    for index, part in enumerate(parts):
        data = _policy_object(root, "tree", tree)
        offset = 0
        selected = None
        while offset < len(data):
            end = data.find(b"\0", offset)
            if end < 0 or end + 21 > len(data):
                raise Refusal(POLICY_UNVERIFIED)
            entry = data[offset:end].split(b" ", 1)
            if len(entry) != 2:
                raise Refusal(POLICY_UNVERIFIED)
            if entry[1] == part:
                if selected is not None:
                    raise Refusal(POLICY_UNVERIFIED)
                selected = (entry[0], data[end + 1:end + 21].hex())
            offset = end + 21
        if selected is None:
            raise Refusal(POLICY_UNVERIFIED)
        mode, tree = selected
        if index == len(parts) - 1:
            if mode not in {b"100644", b"100755"}:
                raise Refusal(POLICY_UNVERIFIED)
            return _policy_object(root, "blob", tree)
        if mode != b"40000":
            raise Refusal(POLICY_UNVERIFIED)
    raise Refusal(POLICY_UNVERIFIED)


def _policy_document(data: bytes) -> dict:
    """Closed data grammar; immutable provenance fixes the admitted names."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise ValueError("non-JSON constant")

    try:
        policy = json.loads(data, object_pairs_hook=unique, parse_constant=invalid_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Refusal(POLICY_INVALID) from None
    keys = {"version", "harnesses", "attended_basenames", "evidence_harnesses",
            "messages"}
    if not isinstance(policy, dict) or set(policy) != keys:
        raise Refusal(POLICY_INVALID)
    if type(policy["version"]) is not int or policy["version"] != 1:
        raise Refusal(POLICY_INVALID)
    harnesses = policy["harnesses"]
    if not isinstance(harnesses, dict) or len(harnesses) != 2:
        raise Refusal(POLICY_INVALID)
    for key in ("attended_basenames", "evidence_harnesses"):
        names = policy[key]
        if (
            not isinstance(names, list)
            or any(not isinstance(name, str) or re.fullmatch(r"[a-z][a-z0-9-]*", name) is None
                   for name in names)
            or len(set(names)) != len(names)
            or len(names) != (2 if key == "attended_basenames" else 3)
        ):
            raise Refusal(POLICY_INVALID)
    if (
        set(policy["attended_basenames"]) != set(harnesses)
        or not set(harnesses) < set(policy["evidence_harnesses"])
    ):
        raise Refusal(POLICY_INVALID)
    modes = []
    for record in harnesses.values():
        if not isinstance(record, dict) or set(record) != {"mode", "receipt", "loader_flag"}:
            raise Refusal(POLICY_INVALID)
        mode = record["mode"]
        if mode == PRIVATE_MODE:
            if record["receipt"] is not None or record["loader_flag"] is not None:
                raise Refusal(POLICY_INVALID)
        elif mode == MODULE_MODE:
            if (
                not isinstance(record["receipt"], str)
                or re.fullmatch(r"[a-z][a-z0-9-]*", record["receipt"]) is None
                or not isinstance(record["loader_flag"], str)
                or re.fullmatch(r"--[a-z][a-z0-9-]*", record["loader_flag"]) is None
            ):
                raise Refusal(POLICY_INVALID)
        else:
            raise Refusal(POLICY_INVALID)
        modes.append(mode)
    if set(modes) != {PRIVATE_MODE, MODULE_MODE}:
        raise Refusal(POLICY_INVALID)
    messages = policy["messages"]
    if not isinstance(messages, dict) or set(messages) != {
        "missing_harness_usage", "adapter_absent_detail"
    }:
        raise Refusal(POLICY_INVALID)
    for message in messages.values():
        if not isinstance(message, str) or not message.endswith("\n"):
            raise Refusal(POLICY_INVALID)
    # Only these two literal substitutions are admitted; no format language.
    detail = messages["adapter_absent_detail"]
    if detail.count("{supplied}") != 1 or detail.count("{expected}") != 1:
        raise Refusal(POLICY_INVALID)
    remainder = detail.replace("{supplied}", "").replace("{expected}", "")
    if "{" in remainder or "}" in remainder:
        raise Refusal(POLICY_INVALID)
    return policy


def _managed_policy() -> dict:
    """Verify checker and policy at the same externally pinned revision."""
    pin = _policy_pin()
    root = Path(__file__).absolute().parents[2]
    commit = _policy_object(root, "commit", pin[:-1].decode("ascii"))
    first = commit.split(b"\n", 1)[0]
    if re.fullmatch(rb"tree [0-9a-f]{40}", first) is None:
        raise Refusal(POLICY_UNVERIFIED)
    tree = first[5:].decode("ascii")
    checker = Path(__file__).absolute()
    try:
        checker_data = _read_regular(checker, "managed_hook_policy_checker")
        if checker_data != _policy_blob(
            root, tree, (b"skills", b"orchestrate", b"managed_hook_prereq.py")
        ):
            raise Refusal(POLICY_UNVERIFIED)
        data = _read_regular(POLICY_PATH, "managed_hook_policy")
    except Refusal as error:
        if str(error) == POLICY_ABSENT:
            raise
        raise Refusal(POLICY_UNVERIFIED) from None
    if data != _policy_blob(root, tree, (b"scripts", b"managed_hook_policy.json")):
        raise Refusal(POLICY_UNVERIFIED)
    if _policy_pin() != pin:
        raise Refusal(POLICY_UNVERIFIED)
    return _policy_document(data)


def _wired(settings: object, applied: Path) -> bool:
    if not isinstance(settings, dict) or not isinstance(settings.get("hooks"), dict):
        return False
    groups = settings["hooks"].get("PreToolUse")
    if not isinstance(groups, list):
        return False
    for group in groups:
        if not isinstance(group, dict) or group.get("matcher") != "Bash":
            continue
        hooks = group.get("hooks")
        if not isinstance(hooks, list):
            continue
        for hook in hooks:
            if (
                isinstance(hook, dict)
                and hook.get("type") == "command"
                and _command_points_to_applied(hook.get("command"), applied)
            ):
                return True
    return False


def _command_points_to_applied(command: object, applied: Path) -> bool:
    if not isinstance(command, str):
        return False
    if command == str(applied):
        return True
    default_applied = Path(APPLIED).expanduser().absolute()
    return applied == default_applied and command == APPLIED


def _elected_wiring_failure(settings: object, applied: Path) -> str | None:
    """Verify the structural hook entry the elected settings configuration emits."""
    if not isinstance(settings, dict) or not isinstance(settings.get("hooks"), dict):
        return "managed_hook_wiring_unelected"
    groups = settings["hooks"].get("PreToolUse")
    if not isinstance(groups, list):
        return "managed_hook_wiring_unelected"

    matching: list[tuple[int, int, dict[str, object]]] = []
    for group_index, group in enumerate(groups):
        if not isinstance(group, dict) or group.get("matcher") != "Bash":
            continue
        hooks = group.get("hooks")
        if not isinstance(hooks, list):
            continue
        for hook_index, hook in enumerate(hooks):
            if isinstance(hook, dict) and _command_points_to_applied(
                hook.get("command"), applied
            ):
                matching.append((group_index, hook_index, hook))

    if len(matching) != 1:
        return "managed_hook_wiring_unelected"
    group_index, hook_index, hook = matching[0]
    expected = {
        "type": "command",
        "command": hook["command"],
        "timeout": ELECTED_TIMEOUT,
        "statusMessage": ELECTED_STATUS_MESSAGE,
    }
    if hook != expected:
        return "managed_hook_wiring_unelected"
    if hook_index != 0:
        return "managed_hook_wiring_shadowed"
    if group_index != 0:
        for preceding in groups[:group_index]:
            if not isinstance(preceding, dict):
                return "managed_hook_wiring_shadowed"
            matcher = preceding.get("matcher")
            if (
                not isinstance(matcher, str)
                or matcher == "Bash"
                or re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", matcher) is None
            ):
                return "managed_hook_wiring_shadowed"
        return "managed_hook_wiring_unelected"
    return None


def _elected_configuration_failure(settings_path: Path, applied: Path) -> str | None:
    try:
        settings_bytes = _read_regular(settings_path, "managed_hook_settings")
        settings = _strict_json(settings_bytes, "managed_hook_settings_unparseable")
    except Refusal:
        return "managed_hook_wiring_unelected"
    return _elected_wiring_failure(settings, applied)


def _evidence_time(value: object, reason: str) -> dt.datetime:
    if not isinstance(value, str) or UTC_TIMESTAMP_PATTERN.fullmatch(value) is None:
        raise Refusal(reason)
    try:
        parsed = dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise Refusal(reason) from None
    return parsed.replace(tzinfo=dt.timezone.utc)


def _layer1_evidence_failure(path: Path, now_text: str | None) -> str | None:
    try:
        evidence_bytes = _read_regular(path, "layer1_evidence")
    except Refusal:
        return "layer1_evidence_absent"
    try:
        payload = _strict_json(evidence_bytes, "layer1_evidence_failing")
    except Refusal:
        return "layer1_evidence_failing"
    if not isinstance(payload, dict):
        return "layer1_evidence_failing"
    if payload.get("dead_man_ok") is not True:
        unverified = payload.get("unverified")
        checks = payload.get("checks")
        if (
            isinstance(unverified, list)
            and unverified
            and all(isinstance(name, str) for name in unverified)
            and isinstance(checks, dict)
            and all(
                isinstance(check, dict)
                and (check.get("pass") is True or name in unverified)
                for name, check in checks.items()
            )
        ):
            return "layer1_evidence_unverified"
        return "layer1_evidence_failing"
    try:
        checked_at = _evidence_time(payload.get("checked_at"), "layer1_evidence_failing")
        now = (
            _evidence_time(now_text, "layer1_evidence_failing")
            if now_text is not None
            else dt.datetime.now(dt.timezone.utc)
        )
    except Refusal:
        return "layer1_evidence_failing"
    age = now - checked_at
    if age < dt.timedelta(0) or age > EVIDENCE_MAX_AGE:
        return "layer1_evidence_stale"
    return None


def _confinement_evidence_failure(
    path_text: str | None,
    harness: str,
    now_text: str | None,
    expect_principal: str | None = None,
    *,
    policy: dict | None = None,
) -> str | None:
    """Validate ``confinement-evidence/1`` lines against the E4 (A) shape.

    Per ``references/codex-exec-form.md``, the record is the closed seven
    required fields (``schema``, ``harness``, ``principal``, ``probe``,
    ``result``, ``checked_at``, ``details``) plus one ADDITIVE OPTIONAL
    eighth field, ``layer2``, naming the harness's own OS-level confinement
    layer (codex: Seatbelt; claude: sandbox-runtime; omp: GAP until CX22).
    Records with or without ``layer2`` both validate; any other extra key,
    or a ``layer2`` present but not a non-empty string, still refuses. This
    keeps every record minted before ``layer2`` existed valid without a
    schema version bump.
    """
    if not path_text:
        return "confinement_evidence_absent"
    path = Path(path_text).expanduser().absolute()
    try:
        evidence_bytes = _read_regular(path, "confinement_evidence")
        evidence_text = evidence_bytes.decode("utf-8")
    except Refusal:
        return "confinement_evidence_absent"
    except UnicodeDecodeError:
        return "confinement_evidence_absent"

    lines = evidence_text.splitlines()
    if not lines or any(not line for line in lines):
        return "confinement_evidence_absent"
    try:
        records = [
            _strict_json(line, "confinement_evidence_absent") for line in lines
        ]
        now = (
            _evidence_time(now_text, "confinement_evidence_absent")
            if now_text is not None
            else dt.datetime.now(dt.timezone.utc)
        )
    except Refusal:
        return "confinement_evidence_absent"

    expected_keys = {
        "schema",
        "harness",
        "principal",
        "probe",
        "result",
        "checked_at",
        "details",
    }
    expected_keys_with_layer2 = expected_keys | {"layer2"}
    expected_keys_without_principal = expected_keys - {"principal"}
    expected_keys_without_principal_with_layer2 = expected_keys_without_principal | {"layer2"}
    if policy is None:
        policy = _managed_policy()
    selected: list[tuple[dict[str, object], dt.datetime]] = []
    allowed_key_sets = {frozenset(expected_keys), frozenset(expected_keys_with_layer2)}
    if expect_principal is not None:
        allowed_key_sets.update(
            {
                frozenset(expected_keys_without_principal),
                frozenset(expected_keys_without_principal_with_layer2),
            }
        )
    for record in records:
        if not isinstance(record, dict):
            return "confinement_evidence_absent"
        record_keys = set(record)
        if frozenset(record_keys) not in allowed_key_sets:
            return "confinement_evidence_absent"
        if (
            record.get("schema") != "confinement-evidence/1"
            or record.get("harness") not in policy["evidence_harnesses"]
            or record.get("probe") != "touch-home-denied"
            or record.get("result") not in {"denied", "wrote", "error"}
            or (
                "principal" in record
                and (
                    not isinstance(record["principal"], str)
                    or not record["principal"]
                )
            )
            or (
                "principal" not in record
                and (expect_principal is None or record.get("harness") != harness)
            )
            or not isinstance(record.get("details"), str)
            or not record["details"]
        ):
            return "confinement_evidence_absent"
        if "layer2" in record and (
            not isinstance(record["layer2"], str) or not record["layer2"]
        ):
            return "confinement_evidence_absent"
        try:
            checked_at = _evidence_time(
                record.get("checked_at"), "confinement_evidence_absent"
            )
        except Refusal:
            return "confinement_evidence_absent"
        if record["harness"] == harness:
            age = now - checked_at
            if (
                record["result"] != "denied"
                or age < dt.timedelta(0)
                or age > EVIDENCE_MAX_AGE
            ):
                return "confinement_evidence_absent"
            selected.append((record, checked_at))
    if not selected:
        return "confinement_evidence_absent"
    if expect_principal is not None:
        freshest = max(selected, key=lambda item: item[1])[0]
        found_principal = freshest.get("principal")
        if found_principal != expect_principal:
            found = (
                json.dumps(found_principal)
                if found_principal is not None
                else "<missing>"
            )
            return (
                "confinement_evidence_principal_mismatch "
                f"expected={json.dumps(expect_principal)} found={found}"
            )
    return None


def _state_line(
    *,
    installed: bool,
    elected: bool,
    attended_consumed: bool,
    unattended_failure: str | None,
) -> str:
    unattended = "ready" if unattended_failure is None else f"refused:{unattended_failure}"
    attended = "consumed" if attended_consumed else "none"
    return (
        f"prereq_state: installed={'y' if installed else 'n'} "
        f"elected={'y' if elected else 'n'} attended_override={attended} "
        f"unattended={unattended}"
    )


def _argv_flag_loads(argv: object, flag: str, module: str) -> bool:
    """True when the runtime's argv passes ``flag`` with ``module`` as its value.

    ``argv`` is the exec vector the launching lane built for the runtime, as a
    JSON array: element 0 is the runtime's executable and is never read as an
    option. The scan stops at the first ``--`` and at the first token that
    starts with ``--=``, which the runtime also takes as the end of options.
    Each element is one exact token, so flag text inside a brief or prompt
    argument is never a flag; a joined process listing could not tell the two
    apart, and is never read here. The flag matches only as a whole token, and
    its value is the next token, byte-equal to the absolute module path. The
    attached ``flag=value`` form, or a flag with no usable value, refuses as
    unparseable.

    In the runtime's parser only the token directly before the flag can take
    it as an option value, so only that token is read and no option table is
    held here. The flag counts when it is ``argv[1]``, when the token before it
    does not start with ``-``, or when that token is a long option in the
    attached form (starts with ``--`` and contains ``=``), which never takes
    the next token. Any other dash-prefixed token directly before the flag
    may be an option waiting for its value, so it refuses as unparseable,
    whether or not the runtime would in fact take the flag as that value.
    """
    if not isinstance(argv, list) or not all(isinstance(token, str) for token in argv):
        raise Refusal("managed_hook_omp_argv_unparseable")
    loaded = False
    index = 1
    while index < len(argv):
        token = argv[index]
        if token == "--" or token.startswith("--="):
            break
        if token == flag:
            before = argv[index - 1]
            attached = before.startswith("--") and "=" in before
            if index > 1 and before.startswith("-") and not attached:
                raise Refusal("managed_hook_omp_argv_unparseable")
            value = argv[index + 1] if index + 1 < len(argv) else ""
            if not value or value.startswith("-"):
                raise Refusal("managed_hook_omp_argv_unparseable")
            if value == module:
                loaded = True
            index += 2
            continue
        if token.startswith(flag + "="):
            raise Refusal("managed_hook_omp_argv_unparseable")
        index += 1
    return loaded


class GuardHook(NamedTuple):
    """One hook as entry G declares it, after ``_guard_hooks`` checked it.

    G's flag is not kept: ``_guard_hooks`` checks it is byte-equal to the
    checker's flag for the harness and drops it, so no check can scan with
    it. ``checker_flag`` is the value from ``HOOK_LOAD_FLAGS``.
    """

    module: Path
    module_sha256: str
    policy_engine: Path
    policy_engine_sha256: str
    load_proof_kind: str
    checker_flag: str


def _guard_path(value: object) -> Path:
    """An absolute path from G. Only a leading ``~/`` is expanded."""
    if not isinstance(value, str) or GUARD_PATH_PATTERN.fullmatch(value) is None:
        raise Refusal(GUARD_INVALID)
    if any(segment in {".", ".."} for segment in value.split("/")[1:]):
        raise Refusal(GUARD_INVALID)
    if value.startswith("~/"):
        home = Path.home()
        if not home.is_absolute():
            raise Refusal(GUARD_INVALID)
        return home / value[2:]
    return Path(value)


def _guard_hooks(entry: object, harness: str, *, policy: dict | None = None) -> dict[str, GuardHook]:
    """Read entry G with its own exact-key grammar (see ``GUARD_ENTRY``).

    ``{}``, a missing or unknown key, an empty value, a wrong type, an unknown
    load-proof kind, a hook set other than ``GUARD_ENGINE_NAMES``, a flag not
    byte-equal to the checker's flag for ``harness``, or a harness with no
    flag in the verified policy refuses as ``managed_hook_omp_guard_invalid``.
    The hooks are read by the names this file owns, never by iterating G.
    """
    if policy is None:
        policy = _managed_policy()
    record = policy["harnesses"].get(harness)
    return _parse_guard_hooks(entry, record["loader_flag"] if record is not None else None)


def _parse_guard_hooks(entry: object, expected: str | None) -> dict[str, GuardHook]:
    """The caller supplies its own loader flag, never one selected by G."""
    if not isinstance(entry, dict) or set(entry) != GUARD_KEYS:
        raise Refusal(GUARD_INVALID)
    if type(entry["version"]) is not int or entry["version"] != 1:
        raise Refusal(GUARD_INVALID)
    hooks = entry["hooks"]
    if not isinstance(hooks, dict) or set(hooks) != set(GUARD_ENGINE_NAMES):
        raise Refusal(GUARD_INVALID)
    result: dict[str, GuardHook] = {}
    for name in GUARD_ENGINE_NAMES:
        hook = hooks[name]
        if not isinstance(hook, dict) or set(hook) != GUARD_HOOK_KEYS:
            raise Refusal(GUARD_INVALID)
        digests = (hook["module_sha256"], hook["policy_engine_sha256"])
        if any(
            not isinstance(digest, str) or SHA256_PATTERN.fullmatch(digest) is None
            for digest in digests
        ):
            raise Refusal(GUARD_INVALID)
        proof = hook["load_proof"]
        if not isinstance(proof, dict) or not isinstance(proof.get("kind"), str):
            raise Refusal(GUARD_INVALID)
        kind = proof["kind"]
        if kind not in LOAD_PROOF_KINDS or set(proof) != LOAD_PROOF_KINDS[kind]:
            raise Refusal(GUARD_INVALID)
        flag = proof["flag"]
        if (
            not isinstance(flag, str)
            or not flag
            or flag == "--"
            or any(character.isspace() or not character.isprintable() for character in flag)
        ):
            raise Refusal(GUARD_INVALID)
        if not isinstance(expected, str) or not expected or flag != expected:
            raise Refusal(GUARD_INVALID)
        result[name] = GuardHook(
            module=_guard_path(hook["module"]),
            module_sha256=digests[0],
            policy_engine=_guard_path(hook["policy_engine"]),
            policy_engine_sha256=digests[1],
            load_proof_kind=kind,
            checker_flag=expected,
        )
    return result


def _pinned_guard_hooks(harness: str, *, policy: dict | None = None) -> dict[str, GuardHook]:
    """Verify the second-family pin now, then read its entry G.

    The pin is the one ``scripts/lane_engine.py`` resolves: the declared
    adapter file at its immutable revision and digest. Its refusal names pass
    through unchanged (``lane_engine_unconfigured`` when none is declared).
    """
    # The socket defines dataclasses, which need their module registered.
    name = "_managed_hook_lane_engine"
    spec = importlib.util.spec_from_file_location(name, LANE_ENGINE)
    if spec is None or spec.loader is None:
        raise Refusal("managed_hook_omp_check_failed")
    socket = importlib.util.module_from_spec(spec)
    sys.modules[name] = socket
    spec.loader.exec_module(socket)
    try:
        selected = socket.require_second_family()
    except socket.Refusal as error:
        raise Refusal(error.token) from None
    return _guard_hooks(selected.entries.get(GUARD_ENTRY), harness, policy=policy)


def _rails_hook_fields_valid(hook: object) -> bool:
    """Type-check one hooks.json entry against Claude Code's command-hook fields.

    Claude Code refuses to load a hook whose fields have the wrong type
    (https://code.claude.com/docs/en/hooks, command hook fields), and an entry
    it cannot load can stop the entries beside it loading too. Only the keys
    in ``RAILS_HOOK_KEYS`` are modelled; any other key, or any other hook type,
    fails here because the checker cannot say how Claude Code treats it.
    """
    if not isinstance(hook, dict) or not set(hook) <= RAILS_HOOK_KEYS:
        return False
    if hook.get("type") != "command":
        return False
    command = hook.get("command")
    if not isinstance(command, str):
        return False
    if not command:
        return False
    if "args" in hook:
        args = hook["args"]
        if not isinstance(args, list):
            return False
        if not all(isinstance(token, str) for token in args):
            return False
    if "timeout" in hook:
        timeout = hook["timeout"]
        if isinstance(timeout, bool):
            return False
        if not isinstance(timeout, (int, float)):
            return False
        if timeout <= 0:
            return False
    if "statusMessage" in hook and not isinstance(hook["statusMessage"], str):
        return False
    if "onFailure" in hook and hook["onFailure"] not in ("continue", "block"):
        return False
    return True


def _rails_hooks_loadable(hooks_config: object) -> bool:
    """Every event, group and entry in the plugin's hooks.json has a shape
    Claude Code loads: an event maps to a list of groups, a group carries only
    ``matcher`` (a string) and ``hooks`` (a list), and every entry passes
    ``_rails_hook_fields_valid``."""
    if not isinstance(hooks_config, dict) or not isinstance(hooks_config.get("hooks"), dict):
        return False
    for groups in hooks_config["hooks"].values():
        if not isinstance(groups, list):
            return False
        for group in groups:
            if not isinstance(group, dict) or not set(group) <= RAILS_GROUP_KEYS:
                return False
            if "matcher" in group and not isinstance(group["matcher"], str):
                return False
            hooks = group.get("hooks")
            if not isinstance(hooks, list):
                return False
            for hook in hooks:
                if not _rails_hook_fields_valid(hook):
                    return False
    return True


def _rails_guard_invocation(hook: object) -> str | None:
    """Classify one plugin hook entry that runs the rails destructive guard.

    Returns ``"direct"`` when the guard file itself is the command (it must
    then be executable), ``"interpreter"`` for the pinned
    ``/usr/bin/env -u NAME ... /bin/bash [--noprofile|--norc|-p ...] GUARD``
    form (bash reads the file, so the executable bit is not what runs it), and
    ``None`` for anything else. The guard must be the last argument.

    The interpreter form needs the env prefix, its ``-u`` names must include
    both ``BASH_ENV`` and ``ENV``, and the bash flags must include ``-p``, so
    bash runs no startup file before the guard. The names and the flags may
    come in any order and repeat; other valid names may be unset too.
    """
    if not isinstance(hook, dict) or not _rails_hook_fields_valid(hook):
        return None
    if hook.get("onFailure") != "block":
        return None
    tokens = [hook["command"], *hook.get("args", [])]
    if tokens == [RAILS_GUARD_REFERENCE]:
        return "direct"
    if tokens[-1] != RAILS_GUARD_REFERENCE:
        return None
    if tokens[0] != "/usr/bin/env":
        return None
    index = 1
    unset: set[str] = set()
    while (
        index + 1 < len(tokens)
        and tokens[index] == "-u"
        and RAILS_ENV_NAME_PATTERN.fullmatch(tokens[index + 1]) is not None
    ):
        unset.add(tokens[index + 1])
        index += 2
    if not RAILS_REQUIRED_UNSETS <= unset:
        return None
    if tokens[index] != "/bin/bash":
        return None
    index += 1
    flags: set[str] = set()
    while index < len(tokens) - 1 and tokens[index] in RAILS_BASH_FLAGS:
        flags.add(tokens[index])
        index += 1
    if RAILS_REQUIRED_BASH_FLAG not in flags:
        return None
    return "interpreter" if index == len(tokens) - 1 else None


def _rails_guard_wiring(hooks_config: object) -> str | None:
    """Find the guard in the plugin's hooks.json as a PreToolUse Bash hook.

    A direct invocation anywhere wins over an interpreter one, so the stricter
    executable check applies whenever any entry execs the file itself. A file
    with any entry Claude Code would not load wires nothing.
    """
    if not isinstance(hooks_config, dict) or not _rails_hooks_loadable(hooks_config):
        return None
    groups = hooks_config["hooks"].get("PreToolUse")
    if not isinstance(groups, list):
        return None
    found: set[str] = set()
    for group in groups:
        if not isinstance(group, dict) or group.get("matcher") != "Bash":
            continue
        if not set(group) <= RAILS_GROUP_KEYS:
            continue
        hooks = group.get("hooks")
        if not isinstance(hooks, list):
            continue
        for hook in hooks:
            invocation = _rails_guard_invocation(hook)
            if invocation is not None:
                found.add(invocation)
    if "direct" in found:
        return "direct"
    if "interpreter" in found:
        return "interpreter"
    return None


def _manifest_name(plugin_root: Path) -> str | None:
    """The ``name`` in a plugin folder's manifest, or ``None`` when the
    manifest is absent, not a regular file, unparseable or names nothing."""
    try:
        data = _read_regular(plugin_root / PLUGIN_MANIFEST, "managed_hook_rails_manifest")
        value = _strict_json(data, "managed_hook_rails_manifest_unparseable")
    except Refusal:
        return None
    if not isinstance(value, dict):
        return None
    name = value.get("name")
    if not isinstance(name, str) or not name:
        return None
    return name


def _session_plugins_may_replace(plugin: str, install: Path) -> bool:
    """True unless every ``CLAUDE_CODE_PLUGIN_DIRS`` entry provably loads a
    plugin of another name.

    Every entry must be an absolute path after ``~`` expansion; a relative
    entry, an empty entry or an empty value counts as a possible replacement
    rather than rely on Claude Code skipping it. Each entry must be a folder
    with its own manifest naming neither the plugin's name nor the installed
    copy's manifest name. A manifest-less folder (named after the folder, or a
    folder of plugins), an archive or a missing path is not modelled, so it
    counts as a possible replacement.
    """
    value = os.environ.get(PLUGIN_DIRS_ENV)
    if value is None:
        return False
    installed_name = _manifest_name(install)
    if installed_name is None:
        return True
    rails_names = {plugin.split("@", 1)[0], installed_name}
    for entry in value.split(os.pathsep):
        path = Path(entry).expanduser()
        # Path("") is ".", so an empty entry or value is relative too.
        if not path.is_absolute():
            return True
        # A missing path or an archive has no readable manifest under it.
        name = _manifest_name(path)
        if name is None or name in rails_names:
            return True
    return False


def _settings_folders(project_dir: Path | None) -> list[Path]:
    """The folders whose ``.claude`` settings files are read.

    ``project_dir`` and every folder above it, when given. Otherwise the
    current directory and every folder above it, plus ``CLAUDE_PROJECT_DIR``
    and every folder above it when that is set. Each start is taken both as
    spelled and with symlinks resolved. Reading more folders can only add
    refusals, so a project root the checker cannot see still has its files
    read as long as it sits above one of these starts.
    """
    if project_dir is not None:
        starts = [project_dir]
    else:
        try:
            starts = [Path(os.getcwd())]
        except OSError:
            raise Refusal(f"{PROJECT_SETTINGS_FILES[0][0]}_stat_failed") from None
        session_root = os.environ.get(PROJECT_DIR_ENV)
        if session_root:
            starts.append(Path(session_root).expanduser().absolute())
    folders: list[Path] = []
    for start in starts:
        for spelled in (start, Path(os.path.realpath(start))):
            for folder in (spelled, *spelled.parents):
                if folder not in folders:
                    folders.append(folder)
    return folders


def _project_settings(
    project_dir: Path | None, user_settings: Path | None = None
) -> list[tuple[str, dict[str, object]]]:
    """Read the project and local settings files in ``_settings_folders``.

    Returns ``(refusal prefix, parsed object)`` for each file present. A file
    that is present but a symlink, not regular, unreadable, unparseable or not
    a JSON object raises its own ``managed_hook_rails_*_settings_*`` refusal.
    ``user_settings`` is skipped where a folder's ``.claude/settings.json`` is
    that file (the home folder): it is read, with its own reasons, as user
    settings.
    """
    user_folder: tuple[str, str] | None = None
    if user_settings is not None:
        user_folder = (os.path.realpath(user_settings.parent), user_settings.name)
    found: list[tuple[str, dict[str, object]]] = []
    for folder in _settings_folders(project_dir):
        for prefix, relative in PROJECT_SETTINGS_FILES:
            path = folder / relative
            if user_folder == (os.path.realpath(path.parent), path.name):
                continue
            try:
                data = _read_regular(path, prefix)
            except Refusal as error:
                if str(error) == f"{prefix}_absent":
                    continue
                raise
            value = _strict_json(data, f"{prefix}_unparseable")
            if not isinstance(value, dict):
                raise Refusal(f"{prefix}_unparseable")
            found.append((prefix, value))
    return found


def _hooks_disabled_failure(
    settings: object, session: list[tuple[str, dict[str, object]]] | str
) -> str | None:
    """Refuse when user, project or local settings set ``disableAllHooks``.

    Claude Code then runs no hooks at all, whichever guard is wired. Any value
    but ``false`` refuses. ``session`` is the project and local settings, or the
    refusal their read raised, which fails closed here too.
    """
    if isinstance(session, str):
        return session
    for scoped in (settings, *(value for _prefix, value in session)):
        if isinstance(scoped, dict) and scoped.get("disableAllHooks", False) is not False:
            return "managed_hook_hooks_disabled"
    return None


def _session_env_failure() -> str | None:
    """Refuse when the session environment changes what Claude Code loads.

    A name refuses when it is present, whatever its value, empty and ``0``
    included. Used for ``--harness claude`` only, on both guard paths.
    """
    if any(name in os.environ for name in CONFIG_LOCATION_ENV):
        return "managed_hook_config_dir_override"
    if any(name in os.environ for name in HOOKS_OFF_ENV):
        return "managed_hook_hooks_disabled"
    return None


def _rails_guard_failure(
    settings: object, session: list[tuple[str, dict[str, object]]] | str = ()
) -> tuple[str | None, str | None]:
    """Check the rails plugin's destructive guard; return ``(failure, plugin)``.

    ``failure`` is ``None`` when the guard is enabled, installed, a regular
    non-symlink file and wired as a PreToolUse Bash hook. It is
    ``managed_hook_rails_not_enabled`` when no ``rails@<marketplace>`` plugin is
    enabled, which the caller treats as "rails is not in play". Every other
    value is a named fail-closed refusal.

    Enabled means ``true`` in user settings and no value but ``true`` for that
    key in the project or local settings (``session``). This does not mirror
    Claude Code's full precedence: a project ``true`` over a user ``false``
    still counts as not enabled.
    """
    if not isinstance(settings, dict):
        return "managed_hook_rails_not_enabled", None
    enabled = settings.get("enabledPlugins")
    if enabled is None:
        return "managed_hook_rails_not_enabled", None
    if not isinstance(enabled, dict):
        return "managed_hook_rails_enabled_unparseable", None
    candidates: list[str] = []
    for key, value in enabled.items():
        if not isinstance(key, str) or not key.startswith("rails@"):
            continue
        if RAILS_PLUGIN_PATTERN.fullmatch(key) is None or not isinstance(value, bool):
            return "managed_hook_rails_enabled_unparseable", None
        if value:
            candidates.append(key)
    if not candidates:
        return "managed_hook_rails_not_enabled", None
    if len(candidates) != 1:
        return "managed_hook_rails_ambiguous", None
    plugin = candidates[0]
    if any(name in os.environ for name in PLUGIN_LOCATION_ENV):
        return "managed_hook_rails_plugin_dir_override", plugin
    if isinstance(session, str):
        return session, plugin
    for prefix, scoped in session:
        scoped_enabled = scoped.get("enabledPlugins")
        if scoped_enabled is None:
            continue
        if not isinstance(scoped_enabled, dict):
            return f"{prefix}_enabled_unparseable", plugin
        if plugin in scoped_enabled and scoped_enabled[plugin] is not True:
            return "managed_hook_rails_not_enabled", None

    prefix = "managed_hook_rails_installed_plugins"
    try:
        registry_bytes = _read_regular(Path(INSTALLED_PLUGINS).expanduser().absolute(), prefix)
        registry = _strict_json(registry_bytes, f"{prefix}_unparseable")
    except Refusal as error:
        return str(error), plugin
    if (
        not isinstance(registry, dict)
        or registry.get("version") != 2
        or not isinstance(registry.get("plugins"), dict)
    ):
        return f"{prefix}_unparseable", plugin
    entries = registry["plugins"].get(plugin)
    if entries is None:
        return "managed_hook_rails_not_installed", plugin
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        return f"{prefix}_unparseable", plugin
    user_entries = [entry for entry in entries if entry.get("scope") == "user"]
    if not user_entries:
        return "managed_hook_rails_not_installed", plugin
    if len(user_entries) != 1:
        return "managed_hook_rails_ambiguous", plugin
    install_text = user_entries[0].get("installPath")
    if not isinstance(install_text, str) or not install_text or not os.path.isabs(install_text):
        return f"{prefix}_unparseable", plugin

    install = Path(install_text)
    try:
        install_stat = os.stat(install)
    except FileNotFoundError:
        return "managed_hook_rails_install_absent", plugin
    except OSError:
        return "managed_hook_rails_install_stat_failed", plugin
    if not stat.S_ISDIR(install_stat.st_mode):
        return "managed_hook_rails_install_absent", plugin
    plugins_root = Path(os.path.realpath(Path(PLUGINS_DIR).expanduser().absolute()))
    try:
        Path(os.path.realpath(install)).relative_to(plugins_root)
        Path(os.path.realpath(install / RAILS_GUARD)).parent.relative_to(plugins_root)
    except ValueError:
        return "managed_hook_rails_install_outside", plugin
    if _session_plugins_may_replace(plugin, install):
        return "managed_hook_rails_plugin_dir_override", plugin

    try:
        hooks_bytes = _read_regular(install / RAILS_HOOKS, "managed_hook_rails_hooks")
        hooks_config = _strict_json(hooks_bytes, "managed_hook_rails_hooks_unparseable")
    except Refusal as error:
        return str(error), plugin
    invocation = _rails_guard_wiring(hooks_config)
    if invocation is None:
        return "managed_hook_rails_unwired", plugin
    try:
        guard_bytes = _read_regular(
            install / RAILS_GUARD,
            "managed_hook_rails_guard",
            executable=invocation == "direct",
        )
    except Refusal as error:
        return str(error), plugin
    # An empty guard prints nothing and exits 0, which Claude Code reads as no
    # opinion. Content beyond that is not checked here.
    if not guard_bytes:
        return "managed_hook_rails_guard_empty", plugin
    return None, plugin


def _check_policy_engine(
    name: str, hook: GuardHook, _argv: object, failures: list[str], passed: set[tuple[str, str]]
) -> None:
    """The policy engine is a regular, executable, non-symlink file whose
    bytes have G's digest."""
    try:
        data = _read_regular(hook.policy_engine, "managed_hook", executable=True)
    except Refusal as error:
        failures.append(str(error))
        return
    passed.update({(name, "policy_engine_regular"), (name, "policy_engine_executable")})
    if hashlib.sha256(data).hexdigest() != hook.policy_engine_sha256:
        failures.append("managed_hook_drift")
        return
    passed.add((name, "policy_engine_digest"))


def _check_module(
    name: str, hook: GuardHook, _argv: object, failures: list[str], passed: set[tuple[str, str]]
) -> None:
    """The hook module is a regular, non-symlink file whose bytes have G's
    digest."""
    try:
        data = _read_regular(hook.module, "managed_hook_omp_adapter_file")
    except Refusal as error:
        failures.append(str(error))
        return
    passed.add((name, "module_regular"))
    if hashlib.sha256(data).hexdigest() != hook.module_sha256:
        failures.append("managed_hook_omp_adapter_drift")
        return
    passed.add((name, "module_digest"))


def _check_load_proof(
    name: str, hook: GuardHook, argv: object, failures: list[str], passed: set[tuple[str, str]]
) -> None:
    """The runtime's argv loads the module. ``_guard_hooks`` admits only the
    ``argv-flag`` kind, so the flag is the whole proof. The scan uses the
    checker's flag, never G's."""
    try:
        loaded = _argv_flag_loads(argv, hook.checker_flag, str(hook.module))
    except Refusal as error:
        failures.append(str(error))
        return
    if not loaded:
        failures.append("managed_hook_omp_adapter_absent")
        return
    passed.add((name, "argv_load"))


# The checks run for each required hook. Each records its own passes; a check
# left out of this tuple leaves its passes unrecorded, which refuses.
GUARD_FILE_CHECKS = (_check_policy_engine, _check_module)
GUARD_CHECKS = (*GUARD_FILE_CHECKS, _check_load_proof)


def verify_guard_installation(entry: object) -> Path:
    """Check installed files only. This is not managed readiness or proof of load."""
    hooks = _parse_guard_hooks(entry, "--hook")
    hook = hooks[DESTRUCTIVE_HOOK]
    failures = _guard_failures(hooks, hook.policy_engine, None, GUARD_FILE_CHECKS, GUARD_FILE_REQUIREMENTS)
    if failures:
        raise Refusal(failures[0])
    return hook.module


def _omp_hook_failures(
    applied: Path, argv: object, harness: str, *, policy: dict | None = None
) -> tuple[list[str], GuardHook | None]:
    """Verify the guard the second-family runtime loads, for ``--harness omp``.

    That runtime never reads settings.json; its lanes load the destructive
    guard's module through argv. Entry G of the pinned engine supplies the
    module and policy-engine paths, their digests and the load proof, as data.
    This function owns every read, compare and argv check, and the argv scan
    uses the verified policy's flag for ``harness``. The module runs the
    policy engine from its own folder under the name in ``GUARD_ENGINE_NAMES``,
    so G's policy engine, and ``--applied``, must be exactly that file. Ready
    needs a recorded pass for every check in ``GUARD_REQUIRED_CHECKS`` for every
    hook in ``OMP_REQUIRED_HOOKS``; a check that recorded nothing refuses
    ``managed_hook_omp_check_unrecorded``. Returns the failures and the
    destructive guard's hook, or ``None`` when G could not be read.
    """
    try:
        hooks = _pinned_guard_hooks(harness, policy=policy)
    except Refusal as error:
        return [str(error)], None
    failures = _guard_failures(hooks, applied, argv, GUARD_CHECKS, GUARD_REQUIRED_CHECKS)
    return failures, hooks[DESTRUCTIVE_HOOK]


def _guard_failures(
    hooks: dict[str, GuardHook], applied: Path, argv: object, checks: tuple, required: tuple[str, ...]
) -> list[str]:
    failures: list[str] = []
    passed: set[tuple[str, str]] = set()
    for name in OMP_REQUIRED_HOOKS:
        hook = hooks[name]
        if hook.policy_engine != hook.module.parent / GUARD_ENGINE_NAMES[name] or (
            name == DESTRUCTIVE_HOOK and applied != hook.policy_engine
        ):
            failures.append("managed_hook_omp_engine_mismatch")
        for check in checks:
            check(name, hook, argv, failures, passed)
    unrecorded = [
        (name, check)
        for name in OMP_REQUIRED_HOOKS
        for check in required
        if (name, check) not in passed
    ]
    if unrecorded and not failures:
        failures.append("managed_hook_omp_check_unrecorded")
    return failures


def _prerequisite_failures(
    source: Path | None,
    applied: Path,
    settings_path: Path,
    harness: str,
    argv: object,
    project_dir: Path | None = None,
) -> tuple[str, ...]:
    return _prerequisite_result(source, applied, settings_path, harness, argv, project_dir)[0]


def _prerequisite_result(
    source: Path | None,
    applied: Path,
    settings_path: Path,
    harness: str,
    argv: object,
    project_dir: Path | None = None,
    *,
    policy: dict | None = None,
) -> tuple[tuple[str, ...], str | None, GuardHook | None]:
    """Return the live failures; on a pass, the guard to name in the
    ``managed_hook_guard:`` line: the ``rails@<marketplace>`` key when the
    rails plugin satisfied the claude check, ``omp-hook`` for a pass on the
    second-family path; and that path's destructive guard as G declares it,
    when G was read.

    ``project_dir`` names the session's project root; the project and local
    settings files read for rails enablement and ``disableAllHooks`` come
    from it and every folder above it (``_settings_folders``). The
    second-family path reads neither ``source`` nor ``settings_path``: G's
    pinned digests stand in for the source bytes.

    ``source`` is ``None`` when no --source was given. Every other path then
    reads the local setting (``_deployment_source``) on each call, never a
    cached answer. An absent setting is a recorded failure, as a missing
    source is, so only a passing rails guard clears it; any other setting
    that does not verify raises its named refusal before any other check
    runs, rails or not."""
    if policy is None:
        policy = _managed_policy()
    record = policy["harnesses"].get(harness)
    mode = record["mode"] if record is not None else None
    failures: list[str] = []
    if mode != MODULE_MODE and source is None:
        try:
            source = Path(_deployment_source()).expanduser().absolute()
        except Refusal as error:
            if str(error) != SOURCE_SETTING_ABSENT:
                raise
            failures.append(SOURCE_SETTING_ABSENT)
    settings: object = None
    session: list[tuple[str, dict[str, object]]] | str = []
    if mode == PRIVATE_MODE:
        try:
            session = _project_settings(project_dir, settings_path)
        except Refusal as error:
            session = str(error)

    def read(path: Path, prefix: str, *, executable: bool = False) -> bytes | None:
        try:
            return _read_regular(path, prefix, executable=executable)
        except Refusal as error:
            failures.append(str(error))
            return None

    # The second-family path checks its policy engine against G's pinned
    # digest instead (``_omp_hook_failures``), never against a source file.
    if mode != MODULE_MODE:
        # With the setting absent there is no source to read or compare.
        source_bytes = read(source, "managed_hook_source") if source is not None else None
        applied_bytes = read(applied, "managed_hook", executable=True)
        if (
            source_bytes is not None
            and applied_bytes is not None
            and source_bytes != applied_bytes
        ):
            failures.append("managed_hook_drift")

    # That runtime never reads settings.json, so its wiring is not part of
    # that verdict; the guard check below stands in for it.
    if mode != MODULE_MODE:
        settings_bytes = read(settings_path, "managed_hook_settings")
        if settings_bytes is not None:
            try:
                settings = _strict_json(settings_bytes, "managed_hook_settings_unparseable")
            except Refusal as error:
                failures.append(str(error))
            else:
                if not _wired(settings, applied):
                    failures.append("managed_hook_unwired")

    # Claude only: when the private guard is not installed and wired, the
    # rails plugin's guard satisfies the check instead. Rails that is enabled
    # but broken reports its own reason first; rails that is not enabled
    # leaves the private-guard failures exactly as they were.
    rails_plugin: str | None = None
    if mode == PRIVATE_MODE and failures and settings is not None:
        try:
            rails_failure, plugin = _rails_guard_failure(settings, session)
        except Exception:  # fail closed on anything the named checks missed
            rails_failure, plugin = "managed_hook_rails_check_failed", None
        if rails_failure is None:
            failures = []
            rails_plugin = plugin
        elif rails_failure != "managed_hook_rails_not_enabled":
            failures.insert(0, rails_failure)

    # After the rails block, so a rails pass cannot clear it: with
    # disableAllHooks set Claude Code runs neither guard.
    if mode == PRIVATE_MODE:
        hooks_failure = _hooks_disabled_failure(settings, session)
        if hooks_failure is not None and hooks_failure not in failures:
            failures.insert(0, hooks_failure)

    # Outside the rails block and last, so it holds whichever guard passed or
    # whether settings could be read, and its reason is the one reported.
    if mode == PRIVATE_MODE:
        env_failure = _session_env_failure()
        if env_failure is not None:
            failures = [env_failure, *(item for item in failures if item != env_failure)]

    # Second-family only: the guard entry G declares, in place of the settings
    # wiring, including the argv load proof. Of its reasons only
    # managed_hook_absent and managed_hook_omp_adapter_absent are in
    # OVERRIDABLE, as before.
    guard_hook: GuardHook | None = None
    if mode == MODULE_MODE:
        try:
            omp_failures, guard_hook = _omp_hook_failures(applied, argv, harness, policy=policy)
        except Exception:  # fail closed on anything the named checks missed
            omp_failures = ["managed_hook_omp_check_failed"]
        failures.extend(omp_failures)

    if record is None:
        failures.append("managed_hook_harness_unparseable")
    if mode != MODULE_MODE and (
        not isinstance(argv, list) or not all(isinstance(token, str) for token in argv)
    ):
        failures.append("managed_hook_omp_argv_unparseable")
    if failures:
        rails_plugin = None
    elif mode == MODULE_MODE:
        rails_plugin = record["receipt"]
    return tuple(failures), rails_plugin, guard_hook


def check(
    source: Path | None,
    applied: Path,
    settings_path: Path,
    harness: str,
    argv: object,
    project_dir: Path | None = None,
) -> None:
    failures = _prerequisite_failures(source, applied, settings_path, harness, argv, project_dir)
    if failures:
        raise Refusal(failures[0])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name, default in (("source", None), ("applied", APPLIED), ("settings", SETTINGS)):
        parser.add_argument(f"--{name}", default=default)
    parser.add_argument("--harness", nargs="?", const="")
    parser.add_argument(
        "--project-dir",
        help="the Claude session's project root: its .claude/settings.json and "
        ".claude/settings.local.json, and those of every folder above it, are "
        "read with --harness claude (default: the current directory and "
        "CLAUDE_PROJECT_DIR, each with every folder above it)",
    )
    parser.add_argument("--running-argv-json", nargs="?", const="", default=None)
    parser.add_argument("--attended-override", nargs="?", const="")
    parser.add_argument("--row", nargs="?", const="")
    parser.add_argument("--sot", nargs="?", const="")
    parser.add_argument("--sot-root", nargs="?", const="")
    parser.add_argument("--process-table-json", nargs="?", const="")
    parser.add_argument("--now", nargs="?", const="")
    parser.add_argument("--layer1-evidence", nargs="?", const="", default=LAYER1_EVIDENCE)
    parser.add_argument(
        "--confinement-evidence",
        nargs="?",
        const="",
        default=DEFAULT_CONFINEMENT_EVIDENCE,
    )
    parser.add_argument("--expect-principal")
    parser.add_argument("--confined", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--unattended", action="store_true")
    args = parser.parse_args()
    try:
        policy = _managed_policy()
    except Refusal as error:
        reason = str(error)
        if args.harness is None and reason == POLICY_ABSENT:
            reason = POLICY_UNVERIFIED
        if args.harness is not None:
            print(_state_line(installed=False, elected=False, attended_consumed=False,
                              unattended_failure=reason))
        sys.stderr.write(f"refuse_builder_spawn: {reason}\n")
        return 2
    if args.harness is None:
        sys.stderr.write(policy["messages"]["missing_harness_usage"])
        return 2
    # Without --source the check reads the local setting where it needs a source.
    source = Path(args.source).expanduser().absolute() if args.source is not None else None
    paths = (
        source,
        *(Path(value).expanduser().absolute() for value in (args.applied, args.settings)),
    )
    project_dir = (
        Path(args.project_dir).expanduser().absolute() if args.project_dir is not None else None
    )
    argv_supplied = args.running_argv_json is not None
    argv_json = args.running_argv_json if argv_supplied else "[]"
    rails_plugin: str | None = None
    guard_hook: GuardHook | None = None
    try:
        argv = _strict_json(argv_json, "managed_hook_omp_argv_unparseable")
        failures, rails_plugin, guard_hook = _prerequisite_result(
            *paths, args.harness, argv, project_dir, policy=policy
        )
    except Refusal as error:
        failures = (str(error),)

    if args.harness == "omp":
        # Election consumes the verified module result, never Claude wiring.
        record = policy["harnesses"].get(args.harness)
        if not failures and not (
            record is not None
            and record["mode"] == MODULE_MODE
            and rails_plugin == record["receipt"]
            and guard_hook is not None
        ):
            failures = ("managed_hook_omp_check_unrecorded",)
        elected_failure = failures[0] if failures else None
    else:
        elected_failure = _elected_configuration_failure(paths[2], paths[1])
    unattended_failure = failures[0] if failures else elected_failure
    if unattended_failure is None:
        layer1_path = Path(args.layer1_evidence).expanduser().absolute()
        unattended_failure = _layer1_evidence_failure(layer1_path, args.now)
    if unattended_failure is None:
        unattended_failure = _confinement_evidence_failure(
            args.confinement_evidence,
            args.harness,
            args.now,
            args.expect_principal,
            policy=policy,
        )

    refusal: Refusal | None = Refusal(failures[0]) if failures else None
    override: AttendedOverride | None = None
    reasons: tuple[str, ...] = ()
    if refusal is not None:
        reason = str(refusal)
        if (
            not args.unattended
            and reason in OVERRIDABLE
            and (args.attended_override is not None or args.row is not None)
        ):
            if args.attended_override is None or args.row is None:
                refusal = Refusal("attended_override_incomplete")
            else:
                try:
                    if args.sot == "" or args.sot_root == "":
                        raise Refusal("attended_override_malformed")
                    if args.sot is None or args.sot_root is None:
                        default_sot, default_sot_root = _default_sot_and_root()
                    sot = (
                        Path(args.sot).expanduser().absolute()
                        if args.sot is not None
                        else default_sot
                    )
                    sot_root = (
                        Path(args.sot_root).expanduser().absolute()
                        if args.sot_root is not None
                        else default_sot_root
                    )
                    override = _authenticate_override(
                        token=args.attended_override,
                        row=args.row,
                        sot=sot,
                        sot_root=sot_root,
                        process_table_json=args.process_table_json,
                        now_text=args.now,
                    )
                    current_policy = _managed_policy()
                    if current_policy != policy:
                        raise Refusal(POLICY_UNVERIFIED)
                    reasons = _prerequisite_result(
                        *paths, args.harness, argv, project_dir, policy=current_policy
                    )[0]
                    _assert_override_covers(override, reasons)
                except Refusal as override_error:
                    refusal = override_error
                except Exception:
                    refusal = Refusal("attended_override_malformed")
                else:
                    refusal = None

    installed = not failures or failures == ("managed_hook_omp_adapter_absent",)
    print(
        _state_line(
            installed=installed,
            elected=elected_failure is None,
            attended_consumed=override is not None and refusal is None,
            unattended_failure=unattended_failure,
        )
    )
    if override is not None and refusal is None:
        print(override.line)
        print(
            "attended_override_consumed: "
            f"token={override.token} sitting=#{override.sitting} "
            f"director={override.director} row={args.row} "
            f"reason={','.join(reasons)} "
            f"expires={override.expires_text}"
        )
        return 0
    if refusal is not None:
        reason = str(refusal)
        sys.stderr.write(f"refuse_builder_spawn: {reason}\n")
        if reason == "managed_hook_omp_adapter_absent":
            supplied = "yes" if argv_supplied else "no"
            expected = (
                f"{guard_hook.checker_flag} {guard_hook.module}"
                if guard_hook is not None
                else "the load proof in guard entry G"
            )
            sys.stderr.write(
                policy["messages"]["adapter_absent_detail"]
                .replace("{supplied}", supplied).replace("{expected}", expected)
            )
        return 2
    if args.unattended and unattended_failure is not None:
        sys.stderr.write(f"refuse_builder_spawn: {unattended_failure}\n")
        return 2
    if rails_plugin is not None:
        print(f"managed_hook_guard: {rails_plugin}")
    print("managed_hook_ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
