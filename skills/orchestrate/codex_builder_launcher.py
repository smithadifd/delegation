#!/usr/bin/env python3
"""Launch the canonical Codex builder inside the shared Git-state guard.

``confinement-evidence/1`` is a seven-field record plus one ADDITIVE OPTIONAL
eighth field: ``schema``, ``harness``, ``principal``, ``probe``, ``result``,
``checked_at``, ``details``, and optionally ``layer2`` (a non-empty string
naming the harness's own OS-level confinement layer; see
``references/codex-exec-form.md``). Missing required keys, or any extra key
other than ``layer2``, refuse unattended launch; records minted before
``layer2`` existed keep validating unchanged.

The ``--add-dir <git-common-dir>`` grant covers the linked worktree metadata a
commit needs, and the guard latches protected Git-state drift. This is
persistence detection, not filesystem-level prevention: read the granted
directory's changes before running git there.

Descendant shutdown is also detection, not prevention: it works from
process-table snapshots. The seat's excluding principal is the layer that
bounds damage.
"""

from __future__ import annotations

import argparse
import importlib.util
import contextlib
import datetime as dt
import json
import os
import re
import selectors
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

import git_state_guard
import builder_return_check

MANAGED_HOOK_PREREQ = Path(__file__).with_name("managed_hook_prereq.py")
TERMINATE_GRACE_SECONDS = 5.0
KILL_GRACE_SECONDS = 5.0
PROCESS_SNAPSHOT_SECONDS = 0.1
# Where the Linux process table is read from. On Linux a process's identity
# is its start time in clock ticks since boot, read from /proc; elsewhere it
# is `ps -o lstart` (see _process_table).
PROC_ROOT = Path("/proc")


def _uses_proc_identity(platform: str) -> bool:
    return platform.startswith("linux")


PROC_STAT_IDENTITY = _uses_proc_identity(sys.platform)
EVIDENCE_MAX_AGE = dt.timedelta(hours=48)
EVIDENCE_SCHEMA = "confinement-evidence/1"
EVIDENCE_KEYS = {
    "schema",
    "harness",
    "principal",
    "probe",
    "result",
    "checked_at",
    "details",
}
EVIDENCE_KEYS_WITH_LAYER2 = EVIDENCE_KEYS | {"layer2"}
UTC_TIMESTAMP = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"
)


class Refusal(Exception):
    """A named fail-closed builder-launch refusal."""


def _facade():
    """The verified launch facade. Never the adapter module."""
    name = "_codex_builder_lane_engine_identity"
    module = sys.modules.get(name)
    if module is not None:
        return module
    path = Path(__file__).resolve().parents[2] / "scripts" / "lane_engine_identity.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise Refusal("lane_engine_unconfigured")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _native_models() -> tuple[str, str]:
    facade = _facade()
    try:
        document, _source = facade.load_choices()
        primary = facade.model_choice(document, "defaults", "native-builder")
        fallback = facade.model_choice(document, "fallbacks", "native-builder")
    except facade.Refusal as error:
        raise Refusal(error.token) from None
    return primary["model"], fallback["model"]


def _native_request(cwd, root, model: str, thinking: str, schema_path, result_path) -> dict:
    """native-build request. Paths keep today's str(Path(...)) normalisation."""
    return {
        "form": "native-build",
        "model": model,
        "thinking": thinking,
        "cwd": str(Path(cwd)),
        "wrapper_cwd": None,
        "roots": [[str(Path(root)), "write"]],
        "config_path": None,
        "background_threshold_ms": None,
        "hook_path": None,
        "output_schema": str(Path(schema_path)),
        "result_path": str(Path(result_path)),
    }


def _engine_call(request: dict) -> dict:
    facade = _facade()
    try:
        return facade.engine_call("A", "launch", request)
    except facade.Refusal as error:
        raise Refusal(error.token) from None


def _admit(worktree: Path, model: str, tier: str, schema_path: Path, result_path: Path) -> None:
    """Prove the engine before the guard is armed. The argv is discarded."""
    _engine_call(_native_request(worktree, worktree, model, tier, schema_path, result_path))


class TerminationSignal(BaseException):
    """A catchable process termination converted into lifecycle unwinding."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


@contextlib.contextmanager
def _catch_sigterm():
    previous = signal.getsignal(signal.SIGTERM)

    def unwind(signum, _frame):
        raise TerminationSignal(signum)

    try:
        signal.signal(signal.SIGTERM, unwind)
    except (OSError, RuntimeError, ValueError):
        raise Refusal("termination_handler_unavailable") from None
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _prerequisite_argv(
    prerequisite_path: Path,
    harness: str,
    driving_surface: str | None,
    running_argv_json: str,
    unattended: bool,
    confinement_evidence: Path | None,
    project_dir: Path | None = None,
) -> list[str]:
    argv = [sys.executable, str(prerequisite_path), "--harness", harness]
    if harness == "claude" and project_dir is not None:
        # The Claude session's project root, whose settings can switch the
        # rails guard or every hook off. Without it the checker reads the
        # launcher's current directory and every folder above it.
        argv.extend(("--project-dir", str(project_dir)))
    if harness == driving_surface:
        argv.extend(("--running-argv-json", running_argv_json))
    if unattended:
        if confinement_evidence is None:
            raise Refusal("confinement_evidence_absent")
        argv.extend(
            ("--unattended", "--confinement-evidence", str(confinement_evidence))
        )
    return argv


def _validate_confinement_evidence(
    path: Path,
    harness: str,
    *,
    now: dt.datetime | None = None,
) -> None:
    """Validate the launcher's independent unattended-start evidence gate."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        raise Refusal("confinement_evidence_absent") from None
    except (OSError, UnicodeError):
        raise Refusal("confinement_evidence_unreadable") from None
    records: list[dict[str, object]] = []

    def reject_constant(_value: str) -> None:
        raise ValueError

    for line in lines:
        if not line:
            raise Refusal("confinement_evidence_malformed")
        try:
            record = json.loads(line, parse_constant=reject_constant)
        except (json.JSONDecodeError, ValueError):
            raise Refusal("confinement_evidence_malformed") from None
        if not isinstance(record, dict):
            raise Refusal("confinement_evidence_malformed")
        record_keys = set(record)
        if record_keys != EVIDENCE_KEYS and record_keys != EVIDENCE_KEYS_WITH_LAYER2:
            raise Refusal("confinement_evidence_schema_invalid")
        if "layer2" in record and (
            not isinstance(record["layer2"], str) or not record["layer2"]
        ):
            raise Refusal("confinement_evidence_schema_invalid")
        if record.get("schema") != EVIDENCE_SCHEMA:
            raise Refusal("confinement_evidence_schema_invalid")
        if not isinstance(record.get("principal"), str) or not record["principal"]:
            raise Refusal("confinement_evidence_principal_invalid")
        if not isinstance(record.get("details"), str) or not record["details"]:
            raise Refusal("confinement_evidence_details_invalid")
        if record.get("result") not in ("denied", "wrote", "error"):
            raise Refusal("confinement_evidence_result_invalid")
        records.append(record)

    matching = [record for record in records if record.get("harness") == harness]
    if not matching:
        raise Refusal("confinement_evidence_harness_missing")
    checked_now = now or dt.datetime.now(dt.timezone.utc)
    if checked_now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    checked_now = checked_now.astimezone(dt.timezone.utc)
    for record in matching:
        result = record.get("result")
        if result != "denied":
            suffix = result if result in ("wrote", "error") else "invalid"
            raise Refusal(f"confinement_evidence_result_{suffix}")
        raw_checked_at = record.get("checked_at")
        if not isinstance(raw_checked_at, str) or not UTC_TIMESTAMP.fullmatch(
            raw_checked_at
        ):
            raise Refusal("confinement_evidence_checked_at_invalid")
        try:
            checked_at = dt.datetime.strptime(
                raw_checked_at, "%Y-%m-%dT%H:%M:%SZ"
            ).replace(tzinfo=dt.timezone.utc)
        except ValueError:
            raise Refusal("confinement_evidence_checked_at_invalid") from None
        if checked_at > checked_now:
            raise Refusal("confinement_evidence_future")
        if checked_now - checked_at > EVIDENCE_MAX_AGE:
            raise Refusal("confinement_evidence_stale")


PR_BODY_IGNORE_PATTERN = "PR-BODY.md"


def _ensure_pr_body_excluded(worktree: Path) -> None:
    """Best-effort exclude so the scratch artifact cannot be committed.

    The exclude only applies to a non-linked checkout, where
    ``git rev-parse --git-path info/exclude`` resolves inside the worktree.
    On a linked worktree git has no per-worktree exclude file; prevention is
    the brief envelope, detection is the return check. Missing or unparseable
    git state is ignored here; the post-build tracking check is the
    fail-closed gate.
    """
    try:
        completed = subprocess.run(
            ["git", "-C", str(worktree), "rev-parse", "--git-path", "info/exclude"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if completed.returncode != 0 or not completed.stdout.strip():
        return
    exclude_path = Path(completed.stdout.strip())
    if not exclude_path.is_absolute():
        exclude_path = worktree / exclude_path
    try:
        if not exclude_path.resolve().is_relative_to(worktree.resolve()):
            return
        if exclude_path.exists():
            existing = exclude_path.read_text(encoding="utf-8").splitlines()
            if any(line.strip() == PR_BODY_IGNORE_PATTERN for line in existing):
                return
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        with open(exclude_path, "a", encoding="utf-8") as fh:
            if fh.tell() > 0:
                fh.write("\n")
            fh.write(f"{PR_BODY_IGNORE_PATTERN}\n")
    except OSError:
        return


def _refuse_if_pr_body_tracked(worktree: Path) -> None:
    """Fail-closed: a DONE return must not leave scratch artifacts tracked."""
    try:
        findings = builder_return_check.check_tracked_scratch(worktree)
    except builder_return_check.GitStateUnreadable:
        raise Refusal("git_state_unreadable") from None
    if findings:
        raise Refusal(findings[0].name)


def _codex_argv(
    worktree: Path,
    common_dir: Path,
    schema_path: Path,
    result_path: Path,
    tier: str,
    brief: str,
    model: str,
) -> list[str]:
    response = _engine_call(_native_request(
        worktree, common_dir, model, tier, schema_path, result_path))
    _codex_argv.last_retry_match = response["retry_match"]
    return [*response["agent"], brief]


def _process_group_gone(process_group: int) -> bool:
    try:
        os.killpg(process_group, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _wait_process_group(process_group: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _process_group_gone(process_group):
            return True
        time.sleep(0.05)
    return _process_group_gone(process_group)


def _proc_process_table(proc_root: Path) -> dict[int, tuple[int, str]]:
    """Read pid, ppid and a clock-independent start identity from /proc.

    Field 22 of /proc/<pid>/stat is the process's start time in clock ticks
    since boot. No change to the wall clock moves it, so the same process
    always carries the same identity, and a reused pid carries a new one.
    A pid that exits between the listing and the read is gone and is left
    out; any other read or parse failure refuses.
    """
    try:
        names = os.listdir(proc_root)
    except OSError:
        raise Refusal("process_enumeration_unavailable") from None
    table: dict[int, tuple[int, str]] = {}
    for name in names:
        if not name.isdigit():
            continue
        try:
            raw = (proc_root / name / "stat").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            raise Refusal("process_enumeration_unavailable") from None
        # The command name (field 2) is parenthesised and may itself hold
        # spaces or parentheses, so fields are counted after the last ")".
        try:
            fields = raw[raw.rindex(b")") + 1 :].split()
            ppid = int(fields[1])
            start_ticks = int(fields[19])
        except (ValueError, IndexError):
            raise Refusal("process_enumeration_unavailable") from None
        table[int(name)] = (ppid, f"boot-ticks {start_ticks}")
    if not table:
        raise Refusal("process_enumeration_unavailable")
    return table


def _process_table() -> dict[int, tuple[int, str]]:
    """Map every pid to its parent pid and a start-time identity.

    The identity tells a snapshotted process apart from a later process that
    reuses its pid, so it must never change for the same process. On Linux,
    procps prints `ps -o lstart` from the kernel's boot time, which the kernel
    recomputes from the wall clock: a clock step across a whole second moves
    every process's lstart by one second, and a snapshotted builder process
    would then read as a different process and be skipped, still running,
    by the shutdown below. Linux therefore reads /proc; macOS's lstart is
    fixed at fork and does not move with the clock.
    """
    if PROC_STAT_IDENTITY:
        return _proc_process_table(PROC_ROOT)
    try:
        completed = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,lstart="],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Refusal("process_enumeration_unavailable") from None
    if completed.returncode != 0:
        raise Refusal("process_enumeration_unavailable")
    table: dict[int, tuple[int, str]] = {}
    try:
        for line in completed.stdout.splitlines():
            pid_text, ppid_text, started = line.strip().split(maxsplit=2)
            table[int(pid_text)] = (int(ppid_text), " ".join(started.split()))
    except (TypeError, ValueError):
        raise Refusal("process_enumeration_unavailable") from None
    return table


def _snapshot_descendants(
    root_pid: int,
    observed: dict[int, str],
) -> dict[int, tuple[int, str]]:
    table = _process_table()
    frontier = {root_pid}
    descendants: set[int] = set()
    while frontier:
        children = {
            pid
            for pid, (ppid, _started) in table.items()
            if ppid in frontier and pid not in descendants
        }
        for pid in children:
            observed[pid] = table[pid][1]
        descendants.update(children)
        frontier = children
    return table


def _matching_descendants(
    table: dict[int, tuple[int, str]], observed: dict[int, str]
) -> set[int]:
    return {
        pid
        for pid, started in observed.items()
        if pid in table and table[pid][1] == started
    }


def _signal_matching_descendants(observed: dict[int, str], signum: int) -> None:
    for pid in sorted(observed):
        table = _process_table()
        if pid not in _matching_descendants(table, {pid: observed[pid]}):
            continue
        try:
            os.kill(pid, signum)
        except ProcessLookupError:
            pass
        except PermissionError:
            raise Refusal("builder_process_tree_not_quiescent") from None


def _wait_descendants_gone(observed: dict[int, str], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _matching_descendants(_process_table(), observed):
            return True
        time.sleep(0.05)
    return not _matching_descendants(_process_table(), observed)


def _terminate_process_tree(
    process: subprocess.Popen[bytes], observed: dict[int, str]
) -> None:
    """Terminate and verify the process-group/observed-descendant union."""
    process_group = process.pid
    enumeration_error: Refusal | None = None
    try:
        _snapshot_descendants(process.pid, observed)
    except Refusal as error:
        enumeration_error = error
    try:
        os.killpg(process_group, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    if not _wait_process_group(process_group, 0):
        try:
            os.killpg(process_group, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=KILL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        _wait_process_group(process_group, KILL_GRACE_SECONDS)

    if enumeration_error is not None:
        raise enumeration_error
    _signal_matching_descendants(observed, signal.SIGTERM)
    if not _wait_descendants_gone(observed, TERMINATE_GRACE_SECONDS):
        _signal_matching_descendants(observed, signal.SIGKILL)
        _wait_descendants_gone(observed, KILL_GRACE_SECONDS)

    table = _process_table()
    if not _process_group_gone(process_group) or _matching_descendants(table, observed):
        raise Refusal("builder_process_tree_not_quiescent")


def _run_builder_process(
    argv: list[str],
    *,
    stdin: int,
    check: bool,
) -> subprocess.CompletedProcess[str]:
    del check
    process = subprocess.Popen(
        argv, stdin=stdin, stderr=subprocess.PIPE, start_new_session=True
    )
    assert process.stderr is not None
    observed: dict[int, str] = {}
    captured_stderr = bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stderr, selectors.EVENT_READ)
            _snapshot_descendants(process.pid, observed)
            while True:
                running = process.poll() is None
                ready = selector.select(PROCESS_SNAPSHOT_SECONDS if running else 0)
                for key, _events in ready:
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    captured_stderr.extend(chunk)
                    while chunk:
                        chunk = chunk[os.write(2, chunk):]
                if process.poll() is None:
                    _snapshot_descendants(process.pid, observed)
                elif not ready or not selector.get_map():
                    break
            returncode = process.wait()
    except BaseException:
        _terminate_process_tree(process, observed)
        raise
    finally:
        process.stderr.close()
    assert returncode is not None
    return subprocess.CompletedProcess(
        argv, returncode, stderr=captured_stderr.decode("utf-8", errors="replace")
    )


def _model_not_supported(completed: subprocess.CompletedProcess[str], retry_match: str) -> bool:
    if completed.returncode == 0 or not retry_match:
        return False
    for line in (completed.stderr or "").splitlines():
        if not line.startswith("ERROR: "):
            continue
        try:
            payload = json.loads(line[len("ERROR: "):])
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict) or payload.get("status") != 400:
            continue
        error = payload.get("error")
        if (
            isinstance(error, dict)
            and error.get("type") == "invalid_request_error"
            and retry_match in str(error.get("message", ""))
        ):
            return True
    return False


def launch_builder(
    *,
    worktree: Path,
    state_path: Path,
    control_path: Path,
    schema_path: Path,
    result_path: Path,
    tier: str,
    brief: str,
    harness: str,
    running_argv_json: str,
    unattended: bool = False,
    confinement_evidence: Path | None = None,
    project_dir: Path | None = None,
    prerequisite_path: Path = MANAGED_HOOK_PREREQ,
    prerequisite_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    codex_runner: Callable[..., subprocess.CompletedProcess[str]] = _run_builder_process,
    before_build: Callable[[Path, Path, Path], None] = git_state_guard.before_build,
    finalize_build: Callable[[Path, Path, bool, bool], None] = git_state_guard.finalize_build,
    state_loader: Callable[
        [Path, Path], tuple[dict[str, object], dict[str, object]]
    ] = git_state_guard._load_bound,
) -> int:
    primary_model, fallback_model = _native_models()
    _admit(worktree, primary_model, tier, schema_path, result_path)
    driving_surface = None
    if harness != "claude":
        try:
            facade = _facade()
            try:
                driving_surface = facade.engine_call("M", "surfaces", {})["driving_surface"]
            except facade.Refusal as error:
                raise Refusal(error.token) from None
        except Refusal:
            raise
        except Exception:
            raise Refusal("builder_harness_identity_unavailable") from None
        if harness != driving_surface:
            raise Refusal("builder_harness_identity_mismatch")
    armed_this_invocation = False
    interrupted = False
    with _catch_sigterm():
        try:
            if unattended:
                if confinement_evidence is None:
                    raise Refusal("confinement_evidence_absent")
                _validate_confinement_evidence(confinement_evidence, harness)
            try:
                prerequisite = prerequisite_runner(
                    _prerequisite_argv(
                        prerequisite_path,
                        harness,
                        driving_surface,
                        running_argv_json,
                        unattended,
                        confinement_evidence,
                        project_dir,
                    ),
                    stdin=subprocess.DEVNULL,
                    check=False,
                )
            except OSError:
                raise Refusal("managed_hook_prereq_exec_failed") from None
            if prerequisite.returncode != 0:
                return prerequisite.returncode

            before_build(worktree, state_path, control_path)
            armed_this_invocation = True
            state, _control = state_loader(state_path, control_path)
            if state.get("status") != "armed":
                raise Refusal("git_state_before_build_failed")
            guarded_worktree = Path(str(state["worktree"]))
            common_dir = Path(str(state["common_dir"]))
            if not guarded_worktree.is_absolute() or not common_dir.is_absolute():
                raise Refusal("git_state_record_unparseable")
            _ensure_pr_body_excluded(guarded_worktree)
            argv = _codex_argv(
                guarded_worktree,
                common_dir,
                schema_path,
                result_path,
                tier,
                brief,
                primary_model,
            )
            fallback_argv = _codex_argv(
                guarded_worktree,
                common_dir,
                schema_path,
                result_path,
                tier,
                brief,
                fallback_model,
            )
            try:
                completed = codex_runner(
                    argv,
                    stdin=subprocess.DEVNULL,
                    check=False,
                )
                retry_match = getattr(_codex_argv, "last_retry_match", "")
                if _model_not_supported(completed, retry_match):
                    primary_id = argv[argv.index("-m") + 1]
                    fallback_id = fallback_argv[fallback_argv.index("-m") + 1]
                    print(
                        f"builder model {primary_id} unsupported; retrying once with {fallback_id}",
                        file=sys.stderr,
                    )
                    completed = codex_runner(
                        fallback_argv,
                        stdin=subprocess.DEVNULL,
                        check=False,
                    )
            except OSError:
                raise Refusal("codex_exec_failed") from None
            if completed.returncode == 0:
                _refuse_if_pr_body_tracked(guarded_worktree)
            return completed.returncode
        except BaseException:
            interrupted = armed_this_invocation
            raise
        finally:
            finalize_build(
                state_path,
                control_path,
                armed_this_invocation,
                interrupted,
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", required=True)
    parser.add_argument("--running-argv-json", default="[]")
    parser.add_argument("--unattended", action="store_true")
    parser.add_argument("--confinement-evidence", type=Path)
    parser.add_argument(
        "--project-dir",
        type=Path,
        help="the Claude session's project root, passed to the pre-check",
    )
    parser.add_argument("--prereq-path", type=Path, default=MANAGED_HOOK_PREREQ)
    parser.add_argument("--worktree", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--control", required=True, type=Path)
    parser.add_argument("--schema", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--tier", required=True, choices=("low", "medium", "high", "xhigh"))
    parser.add_argument("--brief", required=True)
    args = parser.parse_args()
    try:
        return launch_builder(
            worktree=args.worktree,
            state_path=args.state,
            control_path=args.control,
            schema_path=args.schema,
            result_path=args.result,
            tier=args.tier,
            brief=args.brief,
            harness=args.harness,
            running_argv_json=args.running_argv_json,
            unattended=args.unattended,
            confinement_evidence=args.confinement_evidence,
            project_dir=(
                args.project_dir.expanduser().absolute()
                if args.project_dir is not None
                else None
            ),
            prerequisite_path=args.prereq_path,
        )
    except (Refusal, git_state_guard.Refusal) as error:
        sys.stderr.write(f"refuse_builder_spawn: {error}\n")
        return 2
    except TerminationSignal as error:
        return 128 + error.signum


if __name__ == "__main__":
    raise SystemExit(main())
