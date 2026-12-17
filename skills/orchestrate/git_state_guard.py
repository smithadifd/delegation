#!/usr/bin/env python3
"""Latch builder-caused shared Git-state drift before orchestrator Git runs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Callable

SCHEMA = "claude-toolkit.git-state-guard.v2"
CONTROL_SCHEMA = "claude-toolkit.git-state-guard-control.v1"
PRIMARY_FIELDS = (
    "common_config",
    "common_head",
    "worktree_head",
    "worktree_git_pointer",
    "common_hooks",
    "repository_configs",
)
ALL_FIELDS = (*PRIMARY_FIELDS, "active_hooks")
MAX_REPOSITORY_CONFIGS = 256
MAX_INCLUDE_DEPTH = 32


class Refusal(Exception):
    """A named fail-closed refusal."""


def _run_git(worktree: Path, *args: str) -> str:
    try:
        completed = subprocess.run(
            ["git", "-C", str(worktree), *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=10,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Refusal("git_state_resolution_failed") from None
    if completed.returncode != 0 or not completed.stdout.strip():
        raise Refusal("git_state_resolution_failed")
    return completed.stdout.strip()


def _config_include_targets(path: Path) -> tuple[Path, ...]:
    """Read only this config's includes, independent of their conditions."""
    _reject_symlink_components(path)
    try:
        before = path.lstat()
    except FileNotFoundError:
        return ()
    except OSError:
        raise Refusal("git_state_resolution_failed") from None
    if not stat.S_ISREG(before.st_mode):
        raise Refusal("git_state_snapshot_unsupported_type")
    snapshot = _snapshot(path)
    try:
        completed = subprocess.run(
            [
                "git",
                "config",
                "--file",
                str(path),
                "--no-includes",
                "--null",
                "--list",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=10,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Refusal("git_state_resolution_failed") from None
    if completed.returncode != 0 or _snapshot(path) != snapshot:
        raise Refusal("git_state_resolution_race")

    targets = []
    fields = completed.stdout.split(b"\0")
    if fields[-1:] == [b""]:
        fields.pop()
    for entry in fields:
        key, separator, raw_value = entry.partition(b"\n")
        if not separator:
            raise Refusal("git_state_resolution_failed")
        lowered = key.lower()
        if lowered != b"include.path" and not (
            lowered.startswith(b"includeif.") and lowered.endswith(b".path")
        ):
            continue
        try:
            included = Path(os.fsdecode(raw_value)).expanduser()
        except (TypeError, UnicodeError, RuntimeError):
            raise Refusal("git_state_resolution_failed") from None
        if not included.is_absolute():
            included = path.parent / included
        targets.append(Path(os.path.abspath(included)))
    return tuple(targets)


def _repository_config_paths(common: Path, config_worktree: Path) -> tuple[Path, ...]:
    """Close the bounded local include graph, including inactive branches."""
    common_config = common / "config"
    pending = [(common_config, 0), (config_worktree, 0)]
    seen: set[Path] = set()
    protected = {config_worktree}
    while pending:
        path, depth = pending.pop()
        if path in seen:
            continue
        if len(seen) >= MAX_REPOSITORY_CONFIGS:
            raise Refusal("git_state_config_include_limit")
        seen.add(path)
        if path != common_config:
            protected.add(path)
        targets = _config_include_targets(path)
        if targets and depth >= MAX_INCLUDE_DEPTH:
            raise Refusal("git_state_config_include_limit")
        pending.extend((target, depth + 1) for target in targets if target not in seen)
    return tuple(sorted(protected, key=os.fspath))


def _resolve_layout(worktree: Path) -> dict[str, Path]:
    worktree = worktree.resolve(strict=True)

    def resolve_once() -> tuple[Path, Path, Path, Path, tuple[Path, ...]]:
        common = Path(
            _run_git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir")
        )
        active = Path(
            _run_git(worktree, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
        )
        config_worktree = Path(
            _run_git(
                worktree,
                "rev-parse",
                "--path-format=absolute",
                "--git-path",
                "config.worktree",
            )
        )
        worktree_head = Path(
            _run_git(
                worktree,
                "rev-parse",
                "--path-format=absolute",
                "--git-path",
                "HEAD",
            )
        )
        if not all(
            path.is_absolute()
            for path in (common, active, config_worktree, worktree_head)
        ):
            raise Refusal("git_state_resolution_failed")
        configs = tuple(
            path
            for path in _repository_config_paths(common, config_worktree)
            if path != common / "config"
        )
        return common, active, config_worktree, worktree_head, configs

    first = resolve_once()
    second = resolve_once()
    if first != second:
        raise Refusal("git_state_resolution_race")
    common, active, config_worktree, worktree_head, configs = first
    return {
        "worktree": worktree,
        "common_dir": common,
        "active_hooks": active,
        "config_worktree": config_worktree,
        "worktree_head": worktree_head,
        "repository_configs": configs,
    }


def _read_regular(path: Path, before: os.stat_result) -> str:
    if not hasattr(os, "O_NOFOLLOW"):
        raise Refusal("git_state_snapshot_unsupported")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise Refusal("git_state_snapshot_failed") from None
    digest = hashlib.sha256()
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise Refusal("git_state_snapshot_race")
        while chunk := os.read(descriptor, 64 * 1024):
            digest.update(chunk)
        after = os.fstat(descriptor)
    except Refusal:
        raise
    except OSError:
        raise Refusal("git_state_snapshot_failed") from None
    finally:
        os.close(descriptor)
    stable = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    if any(getattr(before, field) != getattr(opened, field) for field in stable):
        raise Refusal("git_state_snapshot_race")
    if any(getattr(opened, field) != getattr(after, field) for field in stable):
        raise Refusal("git_state_snapshot_race")
    return digest.hexdigest()


def _reject_symlink_components(path: Path) -> None:
    """Reject every existing symlink component without resolving through it."""
    absolute = path if path.is_absolute() else path.absolute()
    current = Path(absolute.anchor)
    for component in absolute.parts[1:]:
        current /= component
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            return
        except OSError:
            raise Refusal("git_state_snapshot_failed") from None
        if stat.S_ISLNK(metadata.st_mode):
            raise Refusal("git_state_snapshot_symlink")


def _entry(path: Path) -> dict[str, object]:
    _reject_symlink_components(path)
    try:
        before = path.lstat()
    except FileNotFoundError:
        return {"kind": "absent"}
    except OSError:
        raise Refusal("git_state_snapshot_failed") from None
    mode = stat.S_IMODE(before.st_mode)
    if stat.S_ISLNK(before.st_mode):
        raise Refusal("git_state_snapshot_symlink")
    if stat.S_ISREG(before.st_mode):
        return {"kind": "file", "mode": mode, "sha256": _read_regular(path, before)}
    if stat.S_ISDIR(before.st_mode):
        return {"kind": "directory", "mode": mode}
    raise Refusal("git_state_snapshot_unsupported_type")


def _snapshot_once(path: Path) -> list[dict[str, object]]:
    _reject_symlink_components(path)
    root = _entry(path)
    records: list[dict[str, object]] = [{"path": ".", **root}]
    if root["kind"] != "directory":
        return records
    try:
        descendants = sorted(path.rglob("*"), key=lambda item: item.relative_to(path).as_posix())
    except OSError:
        raise Refusal("git_state_snapshot_failed") from None
    for descendant in descendants:
        records.append({"path": descendant.relative_to(path).as_posix(), **_entry(descendant)})
    return records


def _snapshot(path: Path) -> dict[str, object]:
    first = _snapshot_once(path)
    second = _snapshot_once(path)
    if first != second:
        raise Refusal("git_state_snapshot_race")
    return {"absolute_path": str(path), "entries": first}


def _snapshot_paths(paths: tuple[Path, ...]) -> dict[str, object]:
    return {
        "absolute_paths": [str(path) for path in paths],
        "snapshots": [_snapshot(path) for path in paths],
    }


def _capture_once(layout: dict[str, Path]) -> dict[str, dict[str, object]]:
    common = layout["common_dir"]
    worktree = layout["worktree"]
    return {
        "common_config": _snapshot(common / "config"),
        "common_head": _snapshot(common / "HEAD"),
        "worktree_head": _snapshot(layout["worktree_head"]),
        "worktree_git_pointer": _snapshot(worktree / ".git"),
        "common_hooks": _snapshot(common / "hooks"),
        "repository_configs": _snapshot_paths(layout["repository_configs"]),
        "active_hooks": _snapshot(layout["active_hooks"]),
    }


def _capture(layout: dict[str, Path]) -> dict[str, dict[str, object]]:
    first = _capture_once(layout)
    second = _capture_once(layout)
    if first != second:
        raise Refusal("git_state_snapshot_race")
    return first


def _changed(baseline: dict[str, object], current: dict[str, object]) -> list[str]:
    return [field for field in ALL_FIELDS if baseline.get(field) != current.get(field)]


def _current_against(state: dict[str, object]) -> dict[str, dict[str, object]]:
    baseline = state["baseline"]
    assert isinstance(baseline, dict)
    current = {}
    for field in PRIMARY_FIELDS:
        if field == "repository_configs":
            paths = tuple(Path(str(path)) for path in baseline[field]["absolute_paths"])
            current[field] = _snapshot_paths(paths)
        else:
            current[field] = _snapshot(Path(str(baseline[field]["absolute_path"])))
    primary_changes = [field for field in PRIMARY_FIELDS if baseline.get(field) != current[field]]
    if primary_changes:
        active_path = Path(str(baseline["active_hooks"]["absolute_path"]))
        current["active_hooks"] = _snapshot(active_path)
        return current

    layout = _resolve_layout(Path(str(state["worktree"])))
    if str(layout["common_dir"]) != state["common_dir"]:
        current["worktree_git_pointer"] = {
            "absolute_path": str(layout["common_dir"]),
            "entries": [{"path": ".", "kind": "resolved-common-dir-changed"}],
        }
    if [str(path) for path in layout["repository_configs"]] != baseline[
        "repository_configs"
    ]["absolute_paths"]:
        current["repository_configs"] = _snapshot_paths(layout["repository_configs"])
    current["active_hooks"] = _snapshot(layout["active_hooks"])
    return current


def _strict_json(raw: bytes, schema: str = SCHEMA) -> dict[str, object]:
    def reject_constant(_value: str) -> None:
        raise ValueError

    try:
        value = json.loads(raw, parse_constant=reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise Refusal("git_state_record_unparseable") from None
    if not isinstance(value, dict) or value.get("schema") != schema:
        raise Refusal("git_state_record_unparseable")
    return value


def _load(path: Path) -> dict[str, object]:
    try:
        before = path.lstat()
    except FileNotFoundError:
        raise Refusal("git_state_record_absent") from None
    except OSError:
        raise Refusal("git_state_record_unreadable") from None
    if not stat.S_ISREG(before.st_mode) or stat.S_ISLNK(before.st_mode):
        raise Refusal("git_state_record_not_regular")
    return _strict_json(_read_record(path, before))


def _fingerprint(path: Path) -> dict[str, object]:
    try:
        before = path.lstat()
    except FileNotFoundError:
        raise Refusal("git_state_record_absent") from None
    except OSError:
        raise Refusal("git_state_record_unreadable") from None
    if not stat.S_ISREG(before.st_mode) or stat.S_ISLNK(before.st_mode):
        raise Refusal("git_state_record_not_regular")
    raw = _read_record(path, before)
    return {
        "device": before.st_dev,
        "inode": before.st_ino,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def _load_control(path: Path) -> dict[str, object]:
    try:
        before = path.lstat()
    except (FileNotFoundError, OSError):
        raise Refusal("git_state_control_unavailable") from None
    if not stat.S_ISREG(before.st_mode) or stat.S_ISLNK(before.st_mode):
        raise Refusal("git_state_control_unavailable")
    try:
        control = _strict_json(_read_record(path, before), CONTROL_SCHEMA)
    except Refusal:
        raise Refusal("git_state_control_unavailable") from None
    if not all(
        isinstance(control.get(field), expected)
        for field, expected in (
            ("identity", str),
            ("state_path", str),
            ("control_path", str),
            ("state", dict),
            ("state_fingerprint", dict),
        )
    ):
        raise Refusal("git_state_control_unavailable")
    return control


def _read_record(path: Path, before: os.stat_result) -> bytes:
    if not hasattr(os, "O_NOFOLLOW"):
        raise Refusal("git_state_record_unreadable")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        opened = os.fstat(descriptor)
        chunks = []
        while chunk := os.read(descriptor, 64 * 1024):
            chunks.append(chunk)
        after = os.fstat(descriptor)
    except OSError:
        raise Refusal("git_state_record_unreadable") from None
    finally:
        try:
            os.close(descriptor)
        except (OSError, UnboundLocalError):
            pass
    stable = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    if any(getattr(before, field) != getattr(opened, field) for field in stable):
        raise Refusal("git_state_record_race")
    if any(getattr(opened, field) != getattr(after, field) for field in stable):
        raise Refusal("git_state_record_race")
    return b"".join(chunks)


def _write(path: Path, state: dict[str, object]) -> None:
    if not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW"):
        raise Refusal("git_state_record_write_unsupported")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(state, sort_keys=True, indent=2) + "\n").encode()
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(
            path.parent,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
        )
        try:
            if not stat.S_ISDIR(os.fstat(directory).st_mode):
                raise Refusal("git_state_record_write_failed")
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError:
        raise Refusal("git_state_record_write_failed") from None
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _commit_pair(
    state_path: Path,
    control_path: Path,
    state: dict[str, object],
    control: dict[str, object] | None = None,
) -> None:
    """Persist the evidence record, then bind its bytes and inode in durable control."""
    _write(state_path, state)
    updated_control = {
        "schema": CONTROL_SCHEMA,
        "identity": str(control["identity"]) if control else uuid.uuid4().hex,
        "state_path": str(state_path),
        "control_path": str(control_path),
        "state": state,
        "state_fingerprint": _fingerprint(state_path),
    }
    _write(control_path, updated_control)


def _canonical_record_path(path: Path) -> Path:
    return path.parent.resolve(strict=False) / path.name


def _safe_state_path(path: Path, layout: dict[str, Path]) -> Path:
    candidate = _canonical_record_path(path)
    forbidden = {
        layout["worktree"].resolve(strict=False),
        layout["common_dir"].resolve(strict=False),
        layout["active_hooks"].resolve(strict=False),
        Path(tempfile.gettempdir()).resolve(strict=False),
        Path("/tmp").resolve(strict=False),
        Path("/private/tmp").resolve(strict=False),
        Path("/var/tmp").resolve(strict=False),
    }
    if any(candidate == root or candidate.is_relative_to(root) for root in forbidden):
        raise Refusal("git_state_record_in_builder_writable_root")
    return candidate


def _safe_control_paths(
    state_path: Path, control_path: Path, layout: dict[str, Path]
) -> tuple[Path, Path]:
    state = _safe_state_path(state_path, layout)
    control = _safe_state_path(control_path, layout)
    if state == control:
        raise Refusal("git_state_control_path_conflict")
    return state, control


def _new_state(layout: dict[str, Path], status: str = "initialized") -> dict[str, object]:
    return {
        "schema": SCHEMA,
        "identity": uuid.uuid4().hex,
        "status": status,
        "worktree": str(layout["worktree"]),
        "common_dir": str(layout["common_dir"]),
        "baseline": _capture(layout),
        "changed": [],
    }


def _latch(
    state_path: Path,
    control_path: Path,
    state: dict[str, object],
    control: dict[str, object],
    changes: list[str],
) -> None:
    state["status"] = "refused"
    state["changed"] = changes
    _commit_pair(state_path, control_path, state, control)


def _state_from_control(control: dict[str, object]) -> dict[str, object]:
    return json.loads(json.dumps(control["state"]))


def _latch_from_control(
    state_path: Path,
    control_path: Path,
    control: dict[str, object],
    reason: str,
) -> None:
    state = _state_from_control(control)
    _latch(state_path, control_path, state, control, [reason])


def _load_bound(state_path: Path, control_path: Path) -> tuple[dict[str, object], dict[str, object]]:
    control = _load_control(control_path)
    canonical_state = _canonical_record_path(state_path)
    canonical_control = _canonical_record_path(control_path)
    if (
        str(canonical_state) != control["state_path"]
        or str(canonical_control) != control["control_path"]
    ):
        raise Refusal("git_state_control_target_changed")
    try:
        state = _load(canonical_state)
        fingerprint = _fingerprint(canonical_state)
    except Refusal as error:
        _latch_from_control(canonical_state, canonical_control, control, str(error))
        raise Refusal("git_state_attended_review_required") from None

    expected = control["state_fingerprint"]
    assert isinstance(expected, dict)
    if any(fingerprint.get(field) != expected.get(field) for field in ("device", "inode")):
        _latch_from_control(
            canonical_state,
            canonical_control,
            control,
            "git_state_record_replaced",
        )
        raise Refusal("git_state_attended_review_required")
    if fingerprint.get("sha256") != expected.get("sha256") or state != control["state"]:
        _latch_from_control(
            canonical_state,
            canonical_control,
            control,
            "git_state_record_tampered",
        )
        raise Refusal("git_state_attended_review_required")
    return state, control


def _verify_or_latch(
    state_path: Path,
    control_path: Path,
    state: dict[str, object],
    control: dict[str, object],
) -> None:
    try:
        current = _current_against(state)
        baseline = state["baseline"]
        assert isinstance(baseline, dict)
        changes = _changed(baseline, current)
    except (Refusal, KeyError, TypeError, AssertionError) as error:
        reason = str(error) or "git_state_record_unparseable"
        _latch(state_path, control_path, state, control, [reason])
        raise Refusal("git_state_attended_review_required") from None
    if changes:
        _latch(state_path, control_path, state, control, changes)
        raise Refusal("git_state_attended_review_required")


def initialize(worktree: Path, state_path: Path, control_path: Path) -> None:
    layout = _resolve_layout(worktree)
    state_path, control_path = _safe_control_paths(state_path, control_path, layout)
    for path in (state_path, control_path):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise Refusal("git_state_initialization_failed") from None
        raise Refusal("git_state_already_initialized")
    try:
        state = _new_state(layout)
    except Refusal as error:
        raise Refusal("git_state_initialization_failed") from error
    _commit_pair(state_path, control_path, state)


def before_build(worktree: Path, state_path: Path, control_path: Path) -> None:
    prior, control = _load_bound(state_path, control_path)
    state_path = _canonical_record_path(state_path)
    control_path = _canonical_record_path(control_path)
    if prior.get("status") == "refused":
        raise Refusal("git_state_attended_review_required")
    if prior.get("status") == "armed":
        _latch(
            _canonical_record_path(state_path),
            _canonical_record_path(control_path),
            prior,
            control,
            ["git_state_after_build_required"],
        )
        raise Refusal("git_state_after_build_required")
    if prior.get("status") in ("initialized", "verified", "consumed"):
        _verify_or_latch(state_path, control_path, prior, control)
    else:
        raise Refusal("git_state_record_unparseable")
    try:
        layout = _resolve_layout(worktree)
        state_path, control_path = _safe_control_paths(state_path, control_path, layout)
    except Refusal as error:
        _latch(state_path, control_path, prior, control, [str(error)])
        raise Refusal("git_state_attended_review_required") from None
    if (
        str(layout["worktree"]) != prior.get("worktree")
        or str(layout["common_dir"]) != prior.get("common_dir")
    ):
        _latch(
            state_path,
            control_path,
            prior,
            control,
            ["git_state_record_target_changed"],
        )
        raise Refusal("git_state_attended_review_required")
    prior["status"] = "armed"
    prior["changed"] = []
    _commit_pair(state_path, control_path, prior, control)


def after_build(state_path: Path, control_path: Path) -> None:
    state, control = _load_bound(state_path, control_path)
    state_path = _canonical_record_path(state_path)
    control_path = _canonical_record_path(control_path)
    if state.get("status") == "refused":
        raise Refusal("git_state_attended_review_required")
    if state.get("status") != "armed":
        raise Refusal("git_state_before_build_required")
    _verify_or_latch(state_path, control_path, state, control)
    state["status"] = "verified"
    _commit_pair(state_path, control_path, state, control)


def finalize_build(
    state_path: Path,
    control_path: Path,
    armed_this_invocation: bool,
    interrupted: bool = False,
) -> None:
    state, control = _load_bound(state_path, control_path)
    state_path = _canonical_record_path(state_path)
    control_path = _canonical_record_path(control_path)
    status = state.get("status")
    if status == "armed":
        if interrupted:
            _latch(
                state_path,
                control_path,
                state,
                control,
                ["builder_interrupted"],
            )
            return
        if not armed_this_invocation:
            _latch(
                state_path,
                control_path,
                state,
                control,
                ["git_state_after_build_required"],
            )
            return
        _verify_or_latch(state_path, control_path, state, control)
        state["status"] = "verified"
        _commit_pair(state_path, control_path, state, control)
        return
    if status in ("initialized", "verified", "consumed", "refused"):
        return
    _latch(
        state_path,
        control_path,
        state,
        control,
        ["git_state_record_unparseable"],
    )
    raise Refusal("git_state_attended_review_required")


def guarded_git(
    state_path: Path,
    control_path: Path,
    git_args: list[str],
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> int:
    state, control = _load_bound(state_path, control_path)
    state_path = _canonical_record_path(state_path)
    control_path = _canonical_record_path(control_path)
    if state.get("status") == "refused":
        raise Refusal("git_state_attended_review_required")
    if state.get("status") != "verified":
        raise Refusal("git_state_after_build_required")
    if not git_args:
        raise Refusal("git_state_git_argv_absent")
    target_overrides = ("-C", "--git-dir", "--work-tree")
    if any(
        token in target_overrides
        or token.startswith("--git-dir=")
        or token.startswith("--work-tree=")
        for token in git_args
    ):
        raise Refusal("git_state_git_target_override")
    _verify_or_latch(state_path, control_path, state, control)
    state["status"] = "consumed"
    _commit_pair(state_path, control_path, state, control)
    try:
        completed = runner(
            ["git", "-C", str(state["worktree"]), *git_args],
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        raise Refusal("git_state_git_exec_failed") from None
    return completed.returncode


def attended_review(state_path: Path, control_path: Path, acknowledgement: str) -> None:
    control = _load_control(control_path)
    if (
        str(_canonical_record_path(state_path)) != control["state_path"]
        or str(_canonical_record_path(control_path)) != control["control_path"]
    ):
        raise Refusal("git_state_control_target_changed")
    refused = _state_from_control(control)
    if refused.get("status") != "refused" or not acknowledgement.strip():
        raise Refusal("git_state_attended_review_required")
    layout = _resolve_layout(Path(str(refused["worktree"])))
    state_path, control_path = _safe_control_paths(state_path, control_path, layout)
    state = _new_state(layout, "verified")
    state["status"] = "verified"
    state["attended_review"] = {
        "acknowledgement": acknowledgement,
        "reviewed_changes": refused.get("changed", []),
    }
    _commit_pair(state_path, control_path, state, control)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    initialize_parser = subparsers.add_parser("initialize")
    initialize_parser.add_argument("--worktree", required=True, type=Path)
    initialize_parser.add_argument("--state", required=True, type=Path)
    initialize_parser.add_argument("--control", required=True, type=Path)
    before = subparsers.add_parser("before-build")
    before.add_argument("--worktree", required=True, type=Path)
    before.add_argument("--state", required=True, type=Path)
    before.add_argument("--control", required=True, type=Path)
    after = subparsers.add_parser("after-build")
    after.add_argument("--state", required=True, type=Path)
    after.add_argument("--control", required=True, type=Path)
    git = subparsers.add_parser("git")
    git.add_argument("--state", required=True, type=Path)
    git.add_argument("--control", required=True, type=Path)
    git.add_argument("git_args", nargs=argparse.REMAINDER)
    review = subparsers.add_parser("attended-review")
    review.add_argument("--state", required=True, type=Path)
    review.add_argument("--control", required=True, type=Path)
    review.add_argument("--acknowledgement", required=True)
    args = parser.parse_args()
    try:
        if args.command == "initialize":
            initialize(args.worktree, args.state, args.control)
            print("git_state_initialized")
            return 0
        if args.command == "before-build":
            before_build(args.worktree, args.state, args.control)
            print("git_state_armed")
            return 0
        if args.command == "after-build":
            after_build(args.state, args.control)
            print("git_state_unchanged")
            return 0
        if args.command == "attended-review":
            attended_review(args.state, args.control, args.acknowledgement)
            print("git_state_reviewed")
            return 0
        git_args = args.git_args[1:] if args.git_args[:1] == ["--"] else args.git_args
        return guarded_git(args.state, args.control, git_args)
    except Refusal as error:
        sys.stderr.write(f"refuse_orchestrator_git: {error}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
