#!/usr/bin/env python3
"""Focused command fixtures for launch-seat lifecycle lookup diagnostics."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import errno
import importlib.util
import io
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import threading
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lanes" / "tests"))
from usage_engine_setup import declare_scratch_engine  # noqa: E402

LAUNCH_SEAT = Path(
    os.environ.get(
        "LAUNCH_SEAT_TEST_SCRIPT",
        ROOT / "scripts" / "launch-seat.sh",
    )
)
STAMP = "2026-09-25T12:00:00Z"
TARGET = "DI20-target"
SUCCESSOR = "DI20-successor"
PANE_FIXTURES = Path(__file__).parent / "fixtures" / "pane-prompts"
STALL_POLL_SECONDS = 0.5
# An absolute bound on one run, far above any legitimate launcher run: it only
# ends a run that keeps logging new steps forever, which the stall bound never sees.
CEILING_SECONDS = 600


def run_until_exit_or_stall(
    argv: list[str],
    *,
    progress: Callable[[], object],
    stall: float,
    poll: float = STALL_POLL_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    ceiling: float = CEILING_SECONDS,
    **popen_kwargs: object,
) -> subprocess.CompletedProcess[str]:
    """`subprocess.run(..., text=True, capture_output=True)` that bounds the
    time since the run last did something, never the whole run.

    A launcher that polls a pane nine times pays its per-poll cost nine times,
    so a fixed bound on the whole run turns host load into a failure.
    `progress()` returns a token for everything the run has done so far; the
    run is killed, and `TimeoutExpired` raised with the last token in its
    output, only when the token has not changed for `stall` seconds on `clock`.
    A hung launcher therefore still fails the test, and a slow one that keeps
    stepping does not. A run that never stops stepping is still ended, by
    `ceiling` seconds on `clock` from the start. After the kill it waits for
    the child only, like `subprocess.run`: a grandchild that kept the pipes
    open (the fixture's `exec sleep 600`) cannot wedge the test.
    """
    with subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **popen_kwargs
    ) as process:
        try:
            started = clock()
            last = progress()
            changed_at = started
            while True:
                try:
                    stdout, stderr = process.communicate(timeout=poll)
                    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
                except subprocess.TimeoutExpired:
                    now = clock()
                    token = progress()
                    if token != last:
                        last, changed_at = token, now
                    if now - started >= ceiling:
                        process.kill()
                        process.wait()
                        raise subprocess.TimeoutExpired(
                            argv,
                            ceiling,
                            output=f"still running after the {ceiling}s ceiling; last observed: {last!r}",
                        ) from None
                    if now - changed_at >= stall:
                        process.kill()
                        process.wait()
                        raise subprocess.TimeoutExpired(
                            argv, stall, output=f"no step for {stall}s; last observed: {last!r}"
                        ) from None
        except BaseException:
            process.kill()
            raise


def cmux_uuid(ref: str) -> str:
    """The UUID the fake cmux reports for a short ref under --id-format both."""
    kind, _, number = ref.partition(":")
    group = "8000" if kind == "workspace" else "9000"
    return f"00000000-0000-4000-{group}-{int(number):012d}"


TARGET_WS_UUID = cmux_uuid("workspace:701")
TARGET_SURFACE_UUID = cmux_uuid("surface:71")
# A different workspace that reuses the target's ref and name.
REPLACEMENT_UUID = "ffffffff-ffff-4fff-8fff-ffffffffffff"
FAKE_CMUX_SOURCE = r'''import os
from pathlib import Path
import re
import sys
import time

UUID = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")

args = sys.argv[1:]
with Path(os.environ["CMUX_LOG"]).open("a", encoding="utf-8") as log:
    log.write(" ".join(args) + "\n")
state = Path(os.environ["CMUX_STATE"])
closed = Path(os.environ["CMUX_CLOSED_STATE"])
root = Path(os.environ.get("CMUX_ROOT", str(state.parent)))
busy_seen = root / "cmux-busy-seen"
sendkey_seen = root / "cmux-sendkey-seen"
plain_close_seen = root / "cmux-plain-close-seen"
ids = args[:2] == ["--id-format", "both"]
if ids:
    args = args[2:]


def uuid_for(ref: str) -> str:
    kind, _, number = ref.partition(":")
    group = "8000" if kind == "workspace" else "9000"
    return f"00000000-0000-4000-{group}-{int(number):012d}"


def render(text: str, pattern: str) -> str:
    lines = []
    for line in text.splitlines():
        fields = line.split()
        if ids:
            if not any(UUID.fullmatch(field) for field in fields):
                fields = [
                    item
                    for field in fields
                    for item in ((field, uuid_for(field)) if re.fullmatch(pattern, field) else (field,))
                ]
        else:
            fields = [field for field in fields if not UUID.fullmatch(field)]
        lines.append(" ".join(fields))
    return "\n".join(lines)


def listing(base: str, prefix: str) -> str:
    text = os.environ.get(base, "")
    after_busy = os.environ.get(prefix + "_AFTER_BUSY")
    if after_busy is not None and busy_seen.exists():
        text = after_busy
    after_mark = os.environ.get(prefix + "_AFTER_MARK")
    mark = os.environ.get("CMUX_LIST_MARK")
    if after_mark is not None and mark and Path(mark).exists():
        text = after_mark
    after_key = os.environ.get(prefix + "_AFTER_SENDKEY")
    if after_key is not None and sendkey_seen.exists():
        text = after_key
    after_close = os.environ.get(prefix + "_AFTER_PLAIN_CLOSE")
    if after_close is not None and plain_close_seen.exists():
        text = after_close
    return text


def on_busy_read() -> None:
    busy_seen.touch()
    replace = os.environ.get("CMUX_REPLACE_ON_BUSY")
    if replace:
        path = Path(replace)
        copy = path.with_name(path.name + ".swap")
        copy.write_bytes(path.read_bytes())
        stamp = path.stat()
        os.replace(copy, path)
        os.utime(path, (stamp.st_atime, stamp.st_mtime))
    touch = os.environ.get("CMUX_TOUCH_ON_BUSY")
    if touch:
        future = time.time() + 100
        os.utime(touch, (future, future))
    append = os.environ.get("CMUX_APPEND_ON_BUSY")
    if append:
        path, _, line = append.partition("\t")
        with Path(path).open("a", encoding="utf-8") as stream:
            stream.write(line.replace("\\t", "\t") + "\n")
    drop = os.environ.get("CMUX_DROP_ON_BUSY")
    if drop:
        path, _, needle = drop.partition("\t")
        target = Path(path)
        kept = [row for row in target.read_text(encoding="utf-8").splitlines() if needle not in row]
        target.write_text("".join(row + "\n" for row in kept), encoding="utf-8")
    fifo = os.environ.get("CMUX_FIFO_ON_BUSY")
    if fifo:
        path = Path(fifo)
        path.unlink()
        os.mkfifo(path)


def late_render_pending() -> bool:
    """CMUX_LATE_READS: the typed text is drawn only after this many post-send reads."""
    late = int(os.environ.get("CMUX_LATE_READS", "0"))
    if late <= 0:
        return False
    seen_file = root / "cmux-late-reads"
    seen = int(seen_file.read_text(encoding="utf-8")) if seen_file.exists() else 0
    seen_file.write_text(str(seen + 1), encoding="utf-8")
    return seen < late


if args[:2] == ["workspace", "list"]:
    if os.environ.get("CMUX_LIST_FAIL") == "1" or (
        os.environ.get("CMUX_LIST_FAIL_AFTER_CLOSE") == "1" and closed.exists()
    ):
        raise SystemExit(1)
    if os.environ.get("CMUX_LIST_HANG") == "1":
        time.sleep(600)
    if ids and (
        (os.environ.get("CMUX_LIST_HANG_AFTER_BUSY") == "1" and busy_seen.exists())
        or (os.environ.get("CMUX_LIST_HANG_AFTER_SENDKEY") == "1" and sendkey_seen.exists())
    ):
        time.sleep(600)
    print(render(listing("CMUX_WORKSPACE_LIST_OUTPUT", "CMUX_WORKSPACE_LIST"), r"workspace:\d+"))
elif args[:1] == ["list-pane-surfaces"]:
    if os.environ.get("CMUX_SURFACE_LIST_FAIL") == "1":
        raise SystemExit(1)
    print(render(listing("CMUX_SURFACE_LIST_OUTPUT", "CMUX_SURFACE_LIST"), r"surface:\d+"))
elif args[:1] == ["read-screen"]:
    if os.environ.get("CMUX_READ_HANG") == "1":
        time.sleep(600)
    reads = root / "cmux-reads"
    count = int(reads.read_text(encoding="utf-8")) if reads.exists() else 0
    reads.write_text(str(count + 1), encoding="utf-8")
    busy_reads = int(os.environ.get("CMUX_BUSY_READS", "0"))
    if os.environ.get("CMUX_DIALOG_FILE") and sendkey_seen.exists():
        print(Path(os.environ["CMUX_DIALOG_FILE"]).read_text(encoding="utf-8"))
    elif os.environ.get("CMUX_PROMPT") == "1":
        print("  Protected operation\n\n  Hook requires confirmation before continuing.\n\n  ❯ Approve once\n    Cancel")
    elif os.environ.get("CMUX_BUSY") == "1" or count < busy_reads:
        on_busy_read()
        print("Running focused checks (2m 18s · press esc to interrupt)\n\n❯")
    elif os.environ.get("CMUX_NOT_IDLE") == "1":
        print("Completed output without a top-level input")
    elif os.environ.get("CMUX_BUSY_AFTER_SEND") == "1" and state.exists():
        print("Running focused checks (0m 1s · esc to interrupt)\n\n❯ " + state.read_text(encoding="utf-8"))
    elif state.exists() and late_render_pending():
        print("❯")
    elif state.exists():
        print("❯ " + state.read_text(encoding="utf-8"))
    else:
        print("❯")
elif args[:1] == ["send"]:
    probe = os.environ.get("CMUX_ACK_PROBE")
    if probe:
        ledger = Path(probe).read_text(encoding="utf-8")
        Path(probe + ".at-quit").write_text("ack" if "\tack\t" in ledger else "no-ack", encoding="utf-8")
    send_rc = int(os.environ.get("CMUX_SEND_RC", "0"))
    if send_rc:
        raise SystemExit(send_rc)
    state.write_text(args[args.index("--") + 1], encoding="utf-8")
elif args[:1] == ["send-key"]:
    sendkey_seen.touch()
    key_rc = int(os.environ.get("CMUX_SEND_KEY_RC", "0"))
    if key_rc:
        raise SystemExit(key_rc)
    swap = os.environ.get("CMUX_SYMLINK_LEDGER_ON_SENDKEY")
    if swap:
        ledger_path = Path(swap)
        copy = ledger_path.with_name(ledger_path.name + ".real")
        copy.write_bytes(ledger_path.read_bytes())
        ledger_path.unlink()
        ledger_path.symlink_to(copy)
    marker = os.environ.get("CMUX_EXIT_MARKER")
    if marker and os.environ.get("CMUX_NO_EXIT") != "1":
        Path(marker).touch()
    state.unlink(missing_ok=True)
elif args[:1] in (["close-workspace"], ["close-surface"]):
    if "--force" not in args:
        plain_close_seen.touch()
    if os.environ.get("CMUX_CLOSE_ERROR"):
        print(os.environ["CMUX_CLOSE_ERROR"], file=sys.stderr)
        raise SystemExit(1)
    helper_pids = [
        int(pid) for pid in os.environ.get("CMUX_HELPER_PIDS", "").split() if pid
    ]
    helpers_alive = bool(helper_pids)
    for pid in helper_pids:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            helpers_alive = False
    if (
        os.environ.get("CMUX_CLOSE_CONFIRM") == "1" or helpers_alive
    ) and "--force" not in args:
        print(
            "Error: confirmation_required: Workspace has a running process; retry with --force",
            file=sys.stderr,
        )
        raise SystemExit(1)
    closed.touch()
'''


class LifecycleFixture:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.scratch = root / "scratch"
        self.home = root / "home"
        self.bin = root / "bin"
        self.cmux_log = root / "cmux.log"
        # Stop callbacks for every process and thread a test started that can
        # write into `root`; `stop_writers` runs them before the root is removed.
        self.writers: list[Callable[[], None]] = []
        self.scratch.mkdir()
        self.home.mkdir()
        self.bin.mkdir()
        cmux = self.bin / "cmux"
        cmux.write_text(
            f"#!{shutil.which('python3')}\n" + FAKE_CMUX_SOURCE,
            encoding="utf-8",
        )
        cmux.chmod(0o755)
        sleep = self.bin / "sleep"
        sleep.write_text(
            "#!/bin/sh\n"
            '[ -z "${SLEEP_LOG:-}" ] || printf "%s\\n" "${1-}" >>"$SLEEP_LOG"\n'
            'if [ "${1-}" = 5 ] && [ "${SLEEP_HANG:-}" = 1 ]; then exec /bin/sleep 600; fi\n'
            'if [ "${1-}" = 3 ] && [ -n "${RETIRE_SETTLE_MUTATE:-}" ]; then\n'
            '  printf "%s\\n" "{\\"type\\":\\"progress\\"}" >>"$RETIRE_SETTLE_MUTATE"\n'
            "fi\n"
            'if [ "${1-}" = 3 ] && [ -n "${SETTLE_TOUCH:-}" ]; then : >"$SETTLE_TOUCH"; fi\n'
            'if [ "${1-}" = 3 ] && [ -n "${SETTLE_APPEND_FILE:-}" ]; then\n'
            '  printf "%s\\n" "$SETTLE_APPEND_LINE" >>"$SETTLE_APPEND_FILE"\n'
            "fi\n"
            "/bin/sleep 0.01\n",
            encoding="utf-8",
        )
        sleep.chmod(0o755)
        (self.scratch / "launch-ledger.tsv").write_text("", encoding="utf-8")
        retire_ps = self.bin / "retire-ps"
        retire_ps.write_text(
            "#!/bin/sh\n"
            'pid=""\n'
            'if [ "${1-}" = -ww ]; then pid="${3-}"; else pid="${2-}"; fi\n'
            'if [ "${PS_HANG:-}" = 1 ]; then exec /bin/sleep 600; fi\n'
            'if [ "${PS_UNKNOWN:-}" = 1 ] || { [ -n "${PS_UNKNOWN_FILE:-}" ] && [ -e "$PS_UNKNOWN_FILE" ]; }; then\n'
            '  echo "ps: fixture process table unavailable" >&2\n'
            "  exit 2\n"
            "fi\n"
            '[ -n "${PS_TARGET_PID:-}" ] && [ "$pid" = "$PS_TARGET_PID" ] || exit 1\n'
            "reused=0\n"
            '[ -z "${PS_REUSE_FILE:-}" ] || [ ! -e "$PS_REUSE_FILE" ] || reused=1\n'
            '[ "$reused" = 1 ] || [ ! -e "${PS_REAPED_FILE:-/nonexistent}" ] || exit 1\n'
            'session="${PS_SESSION_ID:-}"\n'
            'if [ "$reused" = 1 ] || { [ -n "${PS_SWAP_FILE:-}" ] && [ -e "$PS_SWAP_FILE" ]; }; then\n'
            "  session=aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa\n"
            "fi\n"
            'case "$*" in\n'
            '  *"-o command="*)\n'
            '    if [ "${PS_HARNESS:-claude}" = omp ]; then\n'
            '      printf "%s --cwd /tmp/DI20-worktree --model claude-opus-5 --thinking high\\n" "${PS_EXECUTABLE:-omp}"\n'
            "    else\n"
            '      printf "%s --model claude-opus-5 --session-id %s\\n" "${PS_EXECUTABLE:-claude}" "$session"\n'
            "    fi\n"
            "    ;;\n"
            '  *"-o lstart="*) printf "%s\\n" "${PS_LSTART:-Fri Sep 25 11:59:58 2026}" ;;\n'
            "esac\n",
            encoding="utf-8",
        )
        retire_ps.chmod(0o755)
        (self.scratch / "seat-lifecycle.tsv").write_text("", encoding="utf-8")

    @property
    def canonical_watch_scratch(self) -> Path:
        return self.scratch / f"watch-{TARGET}"

    def add_launch(self, label: str, workspace: str, pid: str) -> None:
        with (self.scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as ledger:
            ledger.write(
                "\t".join(
                    [
                        STAMP,
                        "ROLL",
                        "claude",
                        "claude-opus-5",
                        "high",
                        "/tmp/DI20-worktree",
                        "/tmp/DI20-brief",
                        workspace,
                        pid,
                        "launched",
                        "-",
                        "-",
                    ]
                )
                + "\n"
            )
        self.add_lifecycle(
            "launch", label, "claude", "/tmp/DI20-worktree", workspace, "-", pid,
            "workspace", "-", cmux_uuid(workspace), "-", "-",
        )

    def add_lifecycle(self, event: str, label: str, *fields: str) -> None:
        row = [STAMP, event, label, *fields]
        if len(row) != 13:
            raise AssertionError(f"lifecycle fixture row has {len(row)} fields, expected 13")
        with (self.scratch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as ledger:
            ledger.write("\t".join(row) + "\n")

    def add_watch(
        self,
        watcher_scratch: Path,
        *,
        watcher_pid: str = "999999",
        device: str = "1",
        inode: str = "1",
        session_id: str = "12345678-1234-4abc-8def-123456789abc",
    ) -> None:
        self.add_lifecycle(
            "watch",
            TARGET,
            "claude",
            "/tmp/DI20-worktree",
            "-",
            session_id,
            watcher_pid,
            str(watcher_scratch),
            "-",
            "-",
            device,
            inode,
        )

    def add_unarmed(self, workspace: str) -> None:
        self.add_lifecycle(
            "watch-unarmed",
            TARGET,
            "claude",
            "/tmp/DI20-worktree",
            workspace,
            "-",
            "999999",
            str(self.canonical_watch_scratch),
            "-",
            "-",
            "-",
            "-",
        )

    def run(
        self,
        command: str,
        *,
        workspace_list: str = "",
        env_update: dict[str, str] | None = None,
        explicit_cmux: bool = False,
        timeout: float = 10,
        extra_args: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess[str]:
        argv = [str(LAUNCH_SEAT), command, TARGET]
        if command in ("acknowledge", "accept-handoff"):
            argv.extend(["--successor", SUCCESSOR])
        argv.extend(["--scratch", str(self.scratch)])
        if command in ("retire", "accept-handoff") and explicit_cmux:
            argv.extend(["--cmux", str(self.bin / "cmux")])
        argv.extend(extra_args)
        env = os.environ.copy()
        env.update(
            {
                "CMUX_LOG": str(self.cmux_log),
                "CMUX_WORKSPACE_LIST_OUTPUT": workspace_list,
                "HOME": str(self.home),
                "XDG_CONFIG_HOME": str(self.home / ".config"),
                "CMUX_STATE": str(self.root / "cmux-state"),
                "PATH": f"{self.bin}{os.pathsep}{env['PATH']}",
                "CMUX_CLOSED_STATE": str(self.root / "cmux-closed"),
                "CMUX_ROOT": str(self.root),
                "SLEEP_LOG": str(self.root / "sleep.log"),
                "TZ": "UTC",
            }
        )
        if env_update:
            env.update(env_update)
        # `timeout` bounds the time since the launcher's last step (a fake cmux
        # call or a nap), not the run: see run_until_exit_or_stall.
        return run_until_exit_or_stall(
            argv,
            progress=self.progress,
            stall=timeout,
            cwd=ROOT,
            env=env,
        )

    def progress(self) -> tuple[int, int]:
        """What the launcher has done so far: bytes in the fake cmux's call log and the nap log."""

        def size(path: Path) -> int:
            try:
                return path.stat().st_size
            except OSError:
                return 0

        return size(self.cmux_log), size(self.root / "sleep.log")

    def stop_writers(self) -> None:
        """Stop every registered writer; fail by name if any does not stop.

        Every writer is attempted, so one stuck writer does not hide another. A
        writer that stopped is dropped, so a second call is a no-op for it; one
        that failed to stop stays registered and is tried again.
        """
        writers, self.writers = self.writers, []
        failures = []
        for stop in writers:
            try:
                stop()
            except AssertionError as error:
                self.writers.append(stop)
                failures.append(str(error))
        if failures:
            raise AssertionError("; ".join(failures))

    def sleeps(self) -> list[str]:
        log = self.root / "sleep.log"
        if not log.exists():
            return []
        return log.read_text(encoding="utf-8").splitlines()

    def reads(self) -> int:
        return sum(1 for call in self.cmux_calls() if call.startswith("read-screen "))

    def cmux_calls(self) -> list[str]:
        if not self.cmux_log.exists():
            return []
        return self.cmux_log.read_text(encoding="utf-8").splitlines()


class LaunchSeatLifecycleTests(unittest.TestCase):
    def fixture(self) -> tuple[tempfile.TemporaryDirectory[str], LifecycleFixture]:
        temp = tempfile.TemporaryDirectory(prefix="launch-seat-lifecycle-")
        return temp, LifecycleFixture(Path(temp.name))

    def test_registered_seat_accepts_canonical_watch_scratch(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            fixture.add_launch(TARGET, "workspace:701", "7001")
            fixture.add_watch(fixture.canonical_watch_scratch)
            fixture.add_launch(SUCCESSOR, "workspace:702", "7002")

            result = fixture.run("acknowledge")

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, f"ACKNOWLEDGED {TARGET} by {SUCCESSOR}\n")
            self.assertEqual(result.stderr, "")
            self.assertEqual(fixture.cmux_calls(), [])

    def test_acknowledge_accepts_legacy_launch_rows(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            fixture.add_launch(TARGET, "workspace:701", "7001")
            fixture.add_watch(fixture.canonical_watch_scratch)
            fixture.add_launch(SUCCESSOR, "workspace:702", "7002")
            ledger = fixture.scratch / "launch-ledger.tsv"
            legacy = [
                "\t".join(line.split("\t")[:11])
                for line in ledger.read_text(encoding="utf-8").splitlines()
            ]
            ledger.write_text("\n".join(legacy) + "\n", encoding="utf-8")

            result = fixture.run("acknowledge")

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                result.stdout, f"ACKNOWLEDGED {TARGET} by {SUCCESSOR}\n"
            )

    def test_mismatched_watch_scratch_reports_recorded_and_canonical_names(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            fixture.add_launch(TARGET, "workspace:701", "7001")
            recorded = fixture.scratch / TARGET
            fixture.add_watch(recorded)
            fixture.add_launch(SUCCESSOR, "workspace:702", "7002")

            result = fixture.run("acknowledge")

            self.assertEqual(result.returncode, 2)
            self.assertEqual(
                result.stderr,
                "launch_seat_lifecycle_watch_scratch_mismatch\n"
                f"watch scratch mismatch for {TARGET}: recorded {recorded}; "
                f"canonical {fixture.canonical_watch_scratch}\n",
            )
            self.assertEqual(result.stdout, "")
            self.assertEqual(fixture.cmux_calls(), [])

    def test_unregistered_seat_reports_missing_launch_evidence(self) -> None:
        for command in ("acknowledge", "retire"):
            with self.subTest(command=command):
                temp, fixture = self.fixture()
                with temp:
                    fixture.add_unarmed("workspace:731")

                    result = fixture.run(command)

                    self.assertEqual(result.returncode, 2)
                    self.assertIn("launch_seat_lifecycle_launch_missing\n", result.stderr)
                    self.assertIn(
                        f"evidence: no launch row in seat-lifecycle.tsv for {TARGET}\n",
                        result.stderr,
                    )
                    self.assertNotIn("launch_seat_retire_label_missing", result.stderr)

    def test_unregistered_seat_prints_exact_manual_close(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            fixture.add_unarmed("workspace:731")

            result = fixture.run("retire")

            self.assertEqual(
                result.stderr,
                "launch_seat_lifecycle_launch_missing\n"
                "MANUAL CLOSE: cmux close-workspace --workspace workspace:731; "
                f"evidence: no launch row in seat-lifecycle.tsv for {TARGET}\n",
            )
            self.assertEqual(fixture.cmux_calls(), [])

    def test_unregistered_seat_discovers_workspace_without_closing_it(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            result = fixture.run(
                "retire", workspace_list=f"workspace:812 {TARGET}\nworkspace:999 neighbor"
            )

            self.assertEqual(result.returncode, 2)
            self.assertIn(
                "MANUAL CLOSE: cmux close-workspace --workspace workspace:812;",
                result.stderr,
            )
            self.assertEqual(fixture.cmux_calls(), ["workspace list"])

    def test_unregistered_seat_without_workspace_says_manual_close_is_unavailable(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            result = fixture.run("acknowledge", workspace_list="workspace:999 neighbor")

            self.assertEqual(result.returncode, 2)
            self.assertEqual(
                result.stderr,
                "launch_seat_lifecycle_launch_missing\n"
                f"MANUAL CLOSE unavailable: no workspace ref recorded or discoverable for {TARGET}; "
                f"evidence: no launch row in seat-lifecycle.tsv for {TARGET}\n",
            )
            self.assertEqual(fixture.cmux_calls(), ["workspace list"])


class ContextWatchLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="launch-seat-context-watch-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.cwd = self.root / "cwd"
        self.watch = self.root / "watch"
        for path in (self.home, self.cwd, self.watch):
            path.mkdir()
        # An empty launch ledger plus launch-seat's lifecycle ledger is a complete,
        # empty lineage; the helper can therefore classify the named pane itself.
        (self.watch / "launch-ledger.tsv").write_text("", encoding="utf-8")
        self.cmux = self.root / "cmux"
        self.cmux.write_text(
            "#!/bin/sh\n"
            "case \"${1-} ${2-}\" in\n"
            "  \"workspace list\") printf '%s\\n' 'workspace:42 context-watch' ;;\n"
            "  \"read-screen --workspace\") printf '%s\\n' 'Claude Code' '────────────────────' '❯' ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        self.cmux.chmod(0o755)
        self.notifications = self.root / "notify-owner.calls"
        self.notifier = self.root / "notify-owner"
        self.notifier.write_text(
            "#!/bin/sh\nprintf '%s\\n' \"$*\" >>\"$CONTEXT_WATCH_NOTIFICATIONS\"\n",
            encoding="utf-8",
        )
        self.notifier.chmod(0o755)
        self.fallback_notifications = self.root / "fallback-notify-owner.calls"
        self.fallback_notifier = self.root / "fallback-notify-owner"
        self.fallback_notifier.write_text(
            "#!/bin/sh\nprintf '%s\\n' \"$*\" >>\"$CONTEXT_WATCH_FALLBACK_NOTIFICATIONS\"\n",
            encoding="utf-8",
        )
        self.fallback_notifier.chmod(0o755)
        shutil.copy2(ROOT / "scripts" / "wait-reply.py", self.watch / "wait-reply.py")
        self.session_id = "12345678-1234-4abc-8def-123456789abc"
        slug = str(self.cwd.resolve()).replace("/", "-")
        project = self.home / ".claude" / "projects" / slug
        project.mkdir(parents=True)
        self.transcript = project / f"{self.session_id}.jsonl"
        self.transcript.write_text(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "usage": {"input_tokens": 1000},
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )

    def launch_env(
        self, env_update: dict[str, str] | None = None
    ) -> dict[str, str]:
        env = os.environ.copy()
        if env_update:
            env.update(env_update)
        env.pop("NOTIFY_OWNER_WEBHOOK_URL", None)
        env.pop("NEEDS_ANDREW_WEBHOOK_URL", None)
        env.update(
            {
                "CLAUDE_TRANSCRIPT_PATH": str(self.transcript),
                "CONTEXT_WATCH_FALLBACK_NOTIFICATIONS": str(self.fallback_notifications),
                "CONTEXT_WATCH_NOTIFICATIONS": str(self.notifications),
                "HOME": str(self.home),
                "LAUNCH_SEAT_NEEDS_ANDREW": str(self.notifier),
            }
        )
        return env

    def start(
        self,
        label: str = "context-watch",
        *,
        env_update: dict[str, str] | None = None,
        ready_file: Path | None = None,
        lifecycle_scratch: Path | None = None,
        kind: str | None = None,
        workspace: str | None = None,
        model: str = "claude-opus-5",
        extra: tuple[str, ...] = (),
    ) -> subprocess.Popen[str]:
        env = self.launch_env(env_update)
        args = [
            str(LAUNCH_SEAT),
            "watch",
            "--scratch",
            str(self.watch),
            "--timeout-min",
            "1",
            "--poll-interval",
            "1",
            "--session-id",
            self.session_id,
            "--label",
            label,
            "--harness",
            "claude",
            "--model",
            model,
            "--cwd",
            str(self.cwd),
            "--cmux",
            str(self.cmux),
        ]
        if kind is not None:
            args.extend(["--kind", kind])
            if kind in {"ROLL", "continuation"} and workspace is None:
                workspace = "workspace:42"
        if workspace is not None:
            args.extend(["--workspace", workspace])
        if ready_file is not None:
            args.extend(["--ready-file", str(ready_file)])
        if lifecycle_scratch is not None:
            args.extend(["--lifecycle-scratch", str(lifecycle_scratch)])
        args.extend(extra)
        process = subprocess.Popen(
            args,
            cwd=ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def wait_for_process_group(pgid: int) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.01)
        raise AssertionError(f"watcher process group {pgid} did not stop")

    @classmethod
    def stop(cls, process: subprocess.Popen[str]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)
        cls.wait_for_process_group(process.pid)

    @classmethod
    def stop_pid(cls, pid: int) -> None:
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            return
        cls.wait_for_process_group(pgid)

    @staticmethod
    def pid_is_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    @staticmethod
    def wait_until(predicate, message: str, *, timeout: float = 5) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        raise AssertionError(message)

    def context_rows(self) -> list[str]:
        path = self.watch / "context.tsv"
        if not path.exists():
            return []
        return path.read_text(encoding="utf-8").splitlines()

    def test_manual_watch_rearms_rail_after_new_ask_within_wake_ceiling(self) -> None:
        # The manual watch exercises pane-idle handling, so its fixture must name a pane.
        guarded_env = self.launch_env(
            {
                "LAUNCH_SEAT_NEEDS_ANDREW": str(self.fallback_notifier),
                "NOTIFY_OWNER_WEBHOOK_URL": "fixture-must-not-escape",
                "NEEDS_ANDREW_WEBHOOK_URL": "fixture-must-not-escape",
            }
        )
        self.assertEqual(guarded_env["LAUNCH_SEAT_NEEDS_ANDREW"], str(self.notifier))
        self.assertNotIn("NOTIFY_OWNER_WEBHOOK_URL", guarded_env)
        self.assertNotIn("NEEDS_ANDREW_WEBHOOK_URL", guarded_env)
        process = self.start(workspace="workspace:42")
        self.wait_until(lambda: len(self.context_rows()) >= 1, "initial context row missing")

        started = time.monotonic()
        (self.watch / "ask-1.md").write_text("QUESTION continue\n", encoding="utf-8")

        stdout, stderr = process.communicate(timeout=4.5)
        self.assertEqual(
            process.returncode,
            0,
            stderr
            + (self.watch / "watcher.out").read_text(encoding="utf-8"),
        )
        self.assertLess(
            time.monotonic() - started,
            # Round-6 loaded fixture (2026-10-25) observed 1.447 s worst;
            # 4.5 s rounds up the row's required 3x wake ceiling.
            4.5,
            "manual watcher did not wake within the 4.5 s bound",
        )
        self.assertIn("ask-1.md: QUESTION continue", stdout)
        rearmed = [
            line.removeprefix("RE-ARMED: ")
            for line in stderr.splitlines()
            if line.startswith("RE-ARMED: ")
        ]
        self.assertEqual(len(rearmed), 1, stderr)
        self.assertIn(f"LATER ASKS: {self.watch / 'watcher.out'}", stderr)
        manual_lines = [
            line.removeprefix("RE-ARM-IF-DEAD: ")
            for line in stderr.splitlines()
            if line.startswith("RE-ARM-IF-DEAD: ")
        ]
        self.assertEqual(len(manual_lines), 1, stderr)
        manual_args = shlex.split(manual_lines[0])
        self.assertNotIn("--ready-file", manual_args)
        self.assertNotIn("RE-ARM: ", stderr)

        successor_pid = int(rearmed[0])
        self.stop_pid(successor_pid)
        self.wait_until(
            lambda: not self.pid_is_alive(successor_pid),
            "detached successor did not stop",
        )

        env = self.launch_env()
        initial_rows = len(self.context_rows())
        manual_process = subprocess.Popen(
            manual_args,
            cwd=ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self.addCleanup(self.stop, manual_process)
        self.wait_until(
            lambda: len(self.context_rows()) > initial_rows,
            "printed re-arm command did not start a watcher",
        )

        started = time.monotonic()
        (self.watch / "ask-2.md").write_text("QUESTION later\n", encoding="utf-8")
        manual_stdout, manual_stderr = manual_process.communicate(timeout=4.5)
        self.assertEqual(manual_process.returncode, 0, manual_stderr)
        self.assertLess(
            time.monotonic() - started,
            # Round-6 loaded fixture (2026-10-25) observed 1.447 s worst;
            # 4.5 s rounds up the row's required 3x wake ceiling.
            4.5,
            "watcher started by printed command did not wake within the 4.5 s bound",
        )
        self.assertIn("ask-2.md: QUESTION later", manual_stdout)
        manual_rearmed = [
            line.removeprefix("RE-ARMED: ")
            for line in manual_stderr.splitlines()
            if line.startswith("RE-ARMED: ")
        ]
        self.assertEqual(len(manual_rearmed), 1, manual_stderr)
        successor_pid = int(manual_rearmed[0])
        self.addCleanup(self.stop_pid, successor_pid)

        with self.transcript.open("a", encoding="utf-8") as transcript:
            transcript.write(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "usage": {"input_tokens": 250000},
                        },
                    }
                )
                + "\n"
            )
        self.wait_until(
            lambda: (self.watch / "WRAP").is_file()
            and (self.watch / "STOP").is_file(),
            "re-armed watcher did not preserve WRAP/STOP after an ask",
        )
        self.assertTrue((self.watch / "watcher.pid.inode").is_file())
        self.assertEqual(
            (self.watch / "watcher.pid").read_text(encoding="ascii").strip(),
            str(successor_pid),
        )
        self.stop_pid(successor_pid)
        self.wait_until(
            lambda: not self.pid_is_alive(successor_pid),
            "detached successor did not stop",
        )
        self.assertFalse(self.fallback_notifications.exists())
        self.assertFalse(
            self.notifications.exists(),
            self.notifications.read_text(encoding="utf-8")
            if self.notifications.exists()
            else "",
        )


    def test_manual_watch_reports_rearm_when_successor_fails_startup(self) -> None:
        lifecycle = self.root / "lifecycle"
        lifecycle.mkdir()
        process = self.start(lifecycle_scratch=lifecycle)
        self.wait_until(lambda: len(self.context_rows()) >= 1, "initial context row missing")
        # The watcher measures the seat first and records its watch row after,
        # so remove the lifecycle file only once that row is written: removing
        # it earlier fails the watcher's own append instead of the successor.
        record = lifecycle / "seat-lifecycle.tsv"
        self.wait_until(
            lambda: record.is_file() and record.read_text(encoding="utf-8").strip() != "",
            "watch row missing from the lifecycle record",
        )
        record.unlink()
        lifecycle.rmdir()

        (self.watch / "ask-1.md").write_text("QUESTION continue\n", encoding="utf-8")
        stdout, stderr = process.communicate(timeout=8)

        self.assertEqual(process.returncode, 2, stderr)
        self.assertIn("ask-1.md: QUESTION continue", stdout)
        self.assertIn("RE-ARM: ", stderr)
        rearm_lines = [
            shlex.split(line.removeprefix("RE-ARM: "))
            for line in stderr.splitlines()
            if line.startswith("RE-ARM: ")
        ]
        self.assertEqual(len(rearm_lines), 1, stderr)
        self.assertNotIn("--ready-file", rearm_lines[0])
        self.assertNotIn("RE-ARMED: ", stderr)

    def test_rearmed_design_watch_still_writes_no_rail_marker(self) -> None:
        process = self.start(
            kind="ROLL",
            model="claude-opus-5-5",
            extra=("--design", "--cmux", "/usr/bin/true"),
        )
        self.wait_until(lambda: len(self.context_rows()) >= 1, "initial context row missing")

        (self.watch / "ask-1.md").write_text("QUESTION continue\n", encoding="utf-8")
        stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn("ask-1.md: QUESTION continue", stdout)
        rearmed = [
            line.removeprefix("RE-ARMED: ")
            for line in stderr.splitlines()
            if line.startswith("RE-ARMED: ")
        ]
        self.assertEqual(len(rearmed), 1, stderr)
        successor_pid = int(rearmed[0])
        self.addCleanup(self.stop_pid, successor_pid)
        manual_lines = [
            shlex.split(line.removeprefix("RE-ARM-IF-DEAD: "))
            for line in stderr.splitlines()
            if line.startswith("RE-ARM-IF-DEAD: ")
        ]
        self.assertEqual(len(manual_lines), 1, stderr)
        self.assertIn("--design", manual_lines[0],
                      "the re-arm command must carry the design marker")

        with self.transcript.open("a", encoding="utf-8") as transcript:
            transcript.write(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "usage": {"input_tokens": 950000},
                        },
                    }
                )
                + "\n"
            )
        self.wait_until(
            lambda: sum("\tpeak=950000\t" in row and row.split("\t")[1] == "launch"
                        for row in self.context_rows()) >= 2,
            "re-armed design watcher did not measure the 950k transcript twice",
        )
        self.assertFalse((self.watch / "WRAP").exists(),
                         "a re-armed design watcher must not write WRAP")
        self.assertFalse((self.watch / "STOP").exists(),
                         "a re-armed design watcher must not write STOP")
        directives = [row for row in self.context_rows()
                      if row.split("\t")[1] in ("STOP-AND-HAND-OFF", "DIET-WARN")]
        self.assertEqual(directives, [],
                         "a re-armed design watcher must record no hand-off directive")
        self.assertNotIn("hand off to a continuation seat", stdout)

    # CS14: detach_watcher returns when its first child exits, while the
    # detached successor writes watcher.pid and watcher.pid.inode later. This
    # stand-in for the real helper delays those writes so the race is
    # deterministic instead of a load-dependent flake.
    SLOW_DETACH_SOURCE = """#!/usr/bin/env python3
import os
import pathlib
import sys
import time

pid_path = pathlib.Path(sys.argv[1])
output_path = pathlib.Path(sys.argv[2])
argv = sys.argv[3:]
mode = os.environ.pop("SLOW_DETACH_MODE")
os.environ.pop("LAUNCH_SEAT_DETACH_WATCHER", None)
if mode == "never":
    raise SystemExit(0)
if os.fork():
    raise SystemExit(0)
os.setsid()
stdin_fd = os.open(os.devnull, os.O_RDONLY)
output_fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
os.dup2(stdin_fd, 0)
os.dup2(output_fd, 1)
os.dup2(output_fd, 2)
os.close(stdin_fd)
os.close(output_fd)
time.sleep(1.0)
temporary = pid_path.with_name(pid_path.name + ".tmp")
temporary.write_text(f"{os.getpid()}\\n", encoding="ascii")
os.replace(temporary, pid_path)
if mode != "pid-only":
    inode_temporary = pid_path.with_name(pid_path.name + ".inode.tmp")
    inode_temporary.write_text(f"{pid_path.stat().st_ino}\\n", encoding="ascii")
    os.replace(inode_temporary, pid_path.with_name(pid_path.name + ".inode"))
os.environ.pop("CLAUDE_TRANSCRIPT_PATH", None)
os.environ.pop("CLAUDE_SESSION_ID", None)
os.execv(argv[0], argv)
"""

    def rearm_with_slow_detach(
        self, mode: str, *, stale_pid_files: bool = False
    ) -> tuple[subprocess.Popen[str], str, str]:
        detach = self.root / "slow-detach"
        detach.write_text(self.SLOW_DETACH_SOURCE, encoding="utf-8")
        detach.chmod(0o755)
        process = self.start(
            env_update={
                "LAUNCH_SEAT_DETACH_WATCHER": str(detach),
                "SLOW_DETACH_MODE": mode,
            }
        )
        self.wait_until(lambda: len(self.context_rows()) >= 1, "initial context row missing")
        pid_file = self.watch / "watcher.pid"
        if stale_pid_files:
            # A detached watcher re-arms from the scratch whose watcher.pid
            # and watcher.pid.inode name the re-arming watcher itself.
            pid_file.write_text(f"{process.pid}\n", encoding="ascii")
            (self.watch / "watcher.pid.inode").write_text(
                f"{pid_file.stat().st_ino}\n", encoding="ascii"
            )
        (self.watch / "ask-1.md").write_text("QUESTION continue\n", encoding="utf-8")
        stdout, stderr = process.communicate(timeout=20)
        # Stop the detached successor even when the parent gave up before it
        # wrote watcher.pid (the pre-fix behavior this class guards against).
        deadline = time.monotonic() + (0 if mode == "never" else 5)
        while time.monotonic() < deadline:
            recorded = pid_file.read_text(encoding="ascii").strip() if pid_file.is_file() else ""
            if recorded.isdigit() and int(recorded) != process.pid:
                self.addCleanup(self.stop_pid, int(recorded))
                break
            time.sleep(0.05)
        return process, stdout, stderr

    def assert_rearmed_by_late_successor(
        self, process: subprocess.Popen[str], stdout: str, stderr: str
    ) -> None:
        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn("ask-1.md: QUESTION continue", stdout)
        rearmed = [
            line.removeprefix("RE-ARMED: ")
            for line in stderr.splitlines()
            if line.startswith("RE-ARMED: ")
        ]
        self.assertEqual(len(rearmed), 1, stderr)
        self.assertEqual(
            rearmed[0],
            (self.watch / "watcher.pid").read_text(encoding="ascii").strip(),
        )
        self.assertNotEqual(int(rearmed[0]), process.pid)
        self.assertNotIn("RE-ARM: ", stderr)
        self.assertNotIn("RE-ARM-FAILED: ", stderr)

    def test_rearm_waits_for_pid_files_written_after_detach_returns(self) -> None:
        process, stdout, stderr = self.rearm_with_slow_detach("late")
        self.assert_rearmed_by_late_successor(process, stdout, stderr)

    def test_rearm_ignores_pid_files_of_the_rearming_watcher(self) -> None:
        process, stdout, stderr = self.rearm_with_slow_detach(
            "late", stale_pid_files=True
        )
        self.assert_rearmed_by_late_successor(process, stdout, stderr)

    def assert_rearm_failed(
        self, process: subprocess.Popen[str], stderr: str
    ) -> list[str]:
        self.assertEqual(process.returncode, 2, stderr)
        self.assertNotIn("RE-ARMED: ", stderr)
        rearm_lines = [
            shlex.split(line.removeprefix("RE-ARM: "))
            for line in stderr.splitlines()
            if line.startswith("RE-ARM: ")
        ]
        self.assertEqual(len(rearm_lines), 1, stderr)
        self.assertNotIn("--ready-file", rearm_lines[0])
        return [
            line.removeprefix("RE-ARM-FAILED: ")
            for line in stderr.splitlines()
            if line.startswith("RE-ARM-FAILED: ")
        ]

    def test_rearm_names_missing_watcher_pid(self) -> None:
        process, _, stderr = self.rearm_with_slow_detach("never")
        self.assertEqual(
            self.assert_rearm_failed(process, stderr),
            [f"watcher.pid missing at {self.watch / 'watcher.pid'} after 5 s"],
            stderr,
        )

    def test_rearm_names_missing_watcher_pid_inode(self) -> None:
        process, _, stderr = self.rearm_with_slow_detach("pid-only")
        self.assertEqual(
            self.assert_rearm_failed(process, stderr),
            [f"watcher.pid.inode missing at {self.watch / 'watcher.pid.inode'} after 5 s"],
            stderr,
        )

    def test_automatically_armed_watch_continues_after_ask(self) -> None:
        ready_file = self.watch / "watcher.ready"
        process = self.start(ready_file=ready_file)
        self.wait_until(ready_file.is_file, "automatically armed watcher never became ready")
        initial_rows = len(self.context_rows())

        (self.watch / "ask-1.md").write_text("QUESTION continue\n", encoding="utf-8")
        self.wait_until(
            lambda: len(self.context_rows()) > initial_rows,
            "automatically armed watcher did not observe the ask",
        )
        time.sleep(1.5)
        self.assertIsNone(process.poll(), "automatically armed watcher exited after an ask")
        with self.transcript.open("a", encoding="utf-8") as transcript:
            transcript.write(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "usage": {"input_tokens": 150000},
                        },
                    }
                )
                + "\n"
            )
        self.wait_until(
            lambda: (self.watch / "WRAP").is_file(),
            "automatically armed watcher did not write WRAP after a later token append",
        )


    def test_missing_transcript_refuses_within_bound(self) -> None:
        self.transcript.unlink()
        started = time.monotonic()
        process = self.start(
            env_update={"LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS": "1"}
        )

        _, stderr = process.communicate(timeout=3)
        self.assertEqual(process.returncode, 2)
        self.assertLess(time.monotonic() - started, 2)
        self.assertTrue(
            stderr.endswith("launch_seat_transcript_unavailable\n"),
            stderr,
        )

    def test_done_receipt_exits_watch(self) -> None:
        process = self.start()
        (self.watch / "done.txt").write_text("DONE complete\n", encoding="utf-8")

        stdout, stderr = process.communicate(timeout=5)

        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn("done.txt: DONE complete", stdout)

    def test_retirement_receipt_exits_watch(self) -> None:
        process = self.start(label="retirement-test")
        (self.watch / "retired-retirement-test.txt").write_text(
            "workspace closed\n", encoding="utf-8"
        )

        stdout, stderr = process.communicate(timeout=5)

        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn("retired: workspace closed", stdout)

    def test_retirement_receipt_exits_wrapped_orchestration_watch(self) -> None:
        (self.watch / "WRAP").write_text("WRAP\n", encoding="utf-8")
        process = self.start(label="wrapped-retirement", kind="ROLL")
        (self.watch / "retired-wrapped-retirement.txt").write_text(
            "workspace closed\n", encoding="utf-8"
        )
        self.wait_until(
            lambda: process.poll() is not None,
            "retirement receipt did not exit a watcher with WRAP",
            # Studio CI exhausted 5 s; 15 s is the new bounded ceiling.
            timeout=15,
        )


        stdout, stderr = process.communicate(timeout=5)

        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn("retired: workspace closed", stdout)


    def test_dead_process_exits_watch(self) -> None:
        lifecycle = self.watch / "seat-lifecycle.tsv"
        lifecycle.write_text(
            "\t".join(
                [
                    STAMP,
                    "launch",
                    "dead-process",
                    "claude",
                    str(self.cwd),
                    "workspace:42",
                    "-",
                    "999999",
                    "workspace",
                    "-",
                    "-",
                    "-",
                    "-",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (self.watch / "done.txt").write_text("DONE fallback\n", encoding="utf-8")

        process = self.start(label="dead-process")
        stdout, stderr = process.communicate(timeout=5)

        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn("dead-process: seat process gone pid=999999", stdout)
        self.assertEqual(self.context_rows(), [])


class QuiescingTemporaryDirectory(tempfile.TemporaryDirectory):
    """A temp directory that is removed only after its fixture's writers have stopped.

    A retire target's reap thread writes `seat-reaped` into the directory when the
    target exits. Removing the directory while that write can still land fails with
    `Directory not empty`, so `cleanup` (which `with temp:` and
    `addCleanup(temp.cleanup)` both reach) stops and joins the writers first.
    If a writer does not stop, the directory is left in place and the test fails.
    """

    fixture: LifecycleFixture | None = None

    def cleanup(self) -> None:
        if self.fixture is not None:
            self.fixture.stop_writers()
        super().cleanup()


class RetireSessionLifecycleTests(unittest.TestCase):
    session_id = "12345678-1234-4abc-8def-123456789abc"
    # The wall-clock bound for a launcher run that is refused after polling a
    # busy pane for the whole idle wait: nine polls, each running the launcher's
    # safe-send and the fake cmux and ps, with the 5 s naps shortened to 10 ms.
    # Measured at about 9 s on a machine already loaded (17 on 14 cores) and
    # 12 s with 14 extra busy loops, so the default 10 s bound expired on a
    # loaded runner. Sixty seconds is the bound the other busy-pane test in
    # this class already uses.
    BUSY_IDLE_WAIT_RUN_TIMEOUT = 60
    # How long a stopped target's reap thread may take to finish its write.
    WRITER_STOP_SECONDS = 5

    def fixture(self) -> tuple[tempfile.TemporaryDirectory[str], LifecycleFixture]:
        temp = QuiescingTemporaryDirectory(prefix="launch-seat-retire-session-")
        fixture = LifecycleFixture(Path(temp.name))
        temp.fixture = fixture
        return temp, fixture

    def start_target(
        self,
        fixture: LifecycleFixture,
        *,
        session_id: str | None = None,
    ) -> tuple[subprocess.Popen[str], Path]:
        marker = fixture.root / "seat-exited"
        reaped = marker.with_name("seat-reaped")
        process = subprocess.Popen(
            [
                shutil.which("python3") or "python3",
                "-c",
                "from pathlib import Path; import sys,time\n"
                "marker=Path(sys.argv[1])\n"
                "while not marker.exists(): time.sleep(0.01)\n",
                str(marker),
                "--session-id",
                session_id or self.session_id,
            ],
            text=True,
        )

        def reap() -> None:
            process.wait()
            if reaped.parent.exists():
                reaped.touch()

        reaper = threading.Thread(target=reap, daemon=True)
        reaper.start()

        def stop() -> None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=self.WRITER_STOP_SECONDS)
                except subprocess.TimeoutExpired:
                    process.kill()
                    raise AssertionError(
                        f"retire target pid {process.pid} did not stop within "
                        f"{self.WRITER_STOP_SECONDS}s of terminate"
                    ) from None
            # The reap thread writes into the fixture root once the target is gone;
            # the root may be removed only after that write has landed.
            reaper.join(timeout=self.WRITER_STOP_SECONDS)
            if reaper.is_alive():
                raise AssertionError(
                    f"the reap thread for retire target pid {process.pid} was still running "
                    f"{self.WRITER_STOP_SECONDS}s after the target stopped"
                )

        fixture.writers.append(stop)
        self.addCleanup(fixture.stop_writers)
        return process, marker

    def start_helper(self, *identity: str) -> subprocess.Popen[str]:
        process = subprocess.Popen(
            [
                shutil.which("python3") or "python3",
                "-c",
                "import time; time.sleep(30)",
                *identity,
            ],
            text=True,
        )

        def stop() -> None:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)

        self.addCleanup(stop)
        return process


    def prepare_retire(
        self,
        fixture: LifecycleFixture,
        target_pid: int,
        *,
        successor: bool = True,
        ack: bool = True,
        predecessor: bool = False,
        shared: bool = False,
        harness: str = "claude",
    ) -> tuple[Path, Path]:
        if predecessor:
            fixture.add_launch("DI20-earlier", "workspace:700", "6999")
        fixture.add_launch(TARGET, "workspace:701", str(target_pid))
        if shared:
            lifecycle = fixture.scratch / "seat-lifecycle.tsv"
            rows = lifecycle.read_text(encoding="utf-8").splitlines()
            fields = rows[-1].split("\t")
            fields[8:10] = ["shared", "surface:71"]
            fields[11] = TARGET_SURFACE_UUID
            rows[-1] = "\t".join(fields)
            lifecycle.write_text("\n".join(rows) + "\n", encoding="utf-8")
        watch_scratch = fixture.canonical_watch_scratch
        watch_scratch.mkdir()
        if harness == "omp":
            # An OMP retire resolves the seat's transcript through the adapter.
            declare_scratch_engine(fixture.root / "engine", fixture.home / ".config")
            transcript = (
                fixture.home
                / ".omp"
                / "agent"
                / "sessions"
                / "-fixture"
                / f"2026-09-25T00-00-00-000Z_{self.session_id}.jsonl"
            )
            transcript.parent.mkdir(parents=True)
            transcript.write_text(
                json.dumps(
                    {
                        "type": "session",
                        "version": 3,
                        "id": self.session_id,
                        "timestamp": "2026-09-25T00:00:00Z",
                        "cwd": "/tmp/DI20-worktree",
                        "title": "fixture",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
        else:
            transcript = fixture.root / f"{self.session_id}.jsonl"
            transcript.write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "usage": {"input_tokens": 1000},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
        metadata = transcript.stat()
        fixture.add_watch(
            watch_scratch,
            device=str(metadata.st_dev),
            inode=str(metadata.st_ino),
        )
        if successor:
            fixture.add_launch(SUCCESSOR, "workspace:702", "7002")
        if ack:
            fixture.add_lifecycle(
                "ack", TARGET, "-", "-", "-", "-", "-", "-", "-", SUCCESSOR, "-", "-"
            )
        if harness == "omp":
            launch_ledger = fixture.scratch / "launch-ledger.tsv"
            launch_rows = launch_ledger.read_text(encoding="utf-8").splitlines()
            for index, line in enumerate(launch_rows):
                fields = line.split("\t")
                if fields[7] == "workspace:701":
                    fields[2] = "omp"
                    launch_rows[index] = "\t".join(fields)
            launch_ledger.write_text("\n".join(launch_rows) + "\n", encoding="utf-8")
            lifecycle = fixture.scratch / "seat-lifecycle.tsv"
            lifecycle_rows = lifecycle.read_text(encoding="utf-8").splitlines()
            for index, line in enumerate(lifecycle_rows):
                fields = line.split("\t")
                if fields[2] == TARGET and fields[1] in {"launch", "watch"}:
                    fields[3] = "omp"
                    lifecycle_rows[index] = "\t".join(fields)
            lifecycle.write_text(
                "\n".join(lifecycle_rows) + "\n", encoding="utf-8"
            )
        return watch_scratch, transcript

    def run_retire(
        self,
        fixture: LifecycleFixture,
        transcript: Path,
        *,
        marker: Path | None = None,
        workspace_list: str | None = None,
        process_session_id: str | None = None,
        env_update: dict[str, str] | None = None,
        command: str = "retire",
        timeout: float = 10,
        extra_args: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess[str]:
        update = {"CLAUDE_TRANSCRIPT_PATH": str(transcript)}
        if marker is not None:
            update["CMUX_EXIT_MARKER"] = str(marker)
        update["LAUNCH_SEAT_PS"] = str(fixture.bin / "retire-ps")
        if marker is not None:
            target_pid = next(
                line.split("\t")[8]
                for line in (fixture.scratch / "launch-ledger.tsv")
                .read_text(encoding="utf-8")
                .splitlines()
                if line.split("\t")[7] == "workspace:701"
            )
            update.update(
                {
                    "CMUX_EXIT_MARKER": str(marker),
                    "PS_TARGET_PID": target_pid,
                    "PS_REAPED_FILE": str(marker.with_name("seat-reaped")),
                    "PS_SESSION_ID": process_session_id or self.session_id,
                }
            )
        if env_update:
            update.update(env_update)
        return fixture.run(
            command,
            workspace_list=workspace_list
            or f"workspace:701 {TARGET}\nworkspace:702 {SUCCESSOR}",
            env_update=update,
            explicit_cmux=True,
            timeout=timeout,
            extra_args=extra_args,
        )

    @staticmethod
    def typed_calls(fixture: LifecycleFixture) -> list[str]:
        return [
            call
            for call in fixture.cmux_calls()
            if call.startswith("send ") or call.startswith("send-key ")
        ]

    @staticmethod
    def close_calls(fixture: LifecycleFixture) -> list[str]:
        return [
            call
            for call in fixture.cmux_calls()
            if call.startswith("close-workspace ") or call.startswith("close-surface ")
        ]

    def test_retire_proves_omp_identity_but_refuses_unprovable_idle_state(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(
                fixture, process.pid, harness="omp"
            )

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={"PS_HARNESS": "omp"},
            )

            self.assertEqual(result.returncode, 2)
            self.assertIn(
                "launch_seat_retire_target_idle_unproven", result.stderr
            )
            self.assertEqual(
                self.typed_calls(fixture),
                [],
                "OMP idle state was not provable but input was typed",
            )
            self.assertEqual(fixture.reads(), 0, "OMP pane was read before refusal")
            self.assertNotIn("5", fixture.sleeps(), "OMP refusal waited")
            self.assertIsNone(process.poll())
    def test_retire_refuses_wrong_omp_executable_before_idle_check(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(
                fixture, process.pid, harness="omp"
            )

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "PS_HARNESS": "omp",
                    "PS_EXECUTABLE": "/tmp/not-omp",
                },
            )

            self.assertEqual(result.returncode, 2)
            self.assertIn("launch_seat_retire_process_identity_unproven", result.stderr)
            self.assertNotIn("launch_seat_retire_target_idle_unproven", result.stderr)
            self.assertEqual(self.typed_calls(fixture), [])
            self.assertIsNone(process.poll())


    def test_retire_checks_all_evidence_before_sending_quit(self) -> None:
        scenarios = [
            (False, False, "launch_seat_retire_missing_successor"),
            (True, False, "launch_seat_retire_no_ack"),
        ]
        for successor, ack, reason in scenarios:
            with self.subTest(reason=reason):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    _, transcript = self.prepare_retire(
                        fixture, process.pid, successor=successor, ack=ack
                    )

                    result = self.run_retire(fixture, transcript, marker=marker)

                    self.assertEqual(
                        self.typed_calls(fixture),
                        [],
                        "failed evidence allowed a keystroke to reach the target",
                    )
                    self.assertIsNone(process.poll(), "failed evidence stopped the target")
                    self.assertEqual(result.returncode, 2)
                    self.assertIn(reason, result.stderr)

    def prepare_self_contained(
        self,
        fixture: LifecycleFixture,
        pid: int,
        kind: str,
        *,
        done: str | None = "DONE finished\n",
        done_age: int = 0,
        predecessor: bool = False,
    ) -> tuple[Path, Path]:
        """A target of `kind` with no ack and no later launch row."""
        watch, transcript = self.prepare_retire(
            fixture, pid, successor=False, ack=False, predecessor=predecessor
        )
        ledger = fixture.scratch / "launch-ledger.tsv"
        rows = ledger.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(rows):
            fields = line.split("\t")
            if fields[7] == "workspace:701":
                fields[1] = kind
                rows[index] = "\t".join(fields)
        ledger.write_text("\n".join(rows) + "\n", encoding="utf-8")
        if done is not None:
            receipt = watch / "done.txt"
            receipt.write_text(done, encoding="utf-8")
            if done_age:
                stamp = transcript.stat().st_mtime - done_age
                os.utime(receipt, (stamp, stamp))
        return watch, transcript

    def test_self_contained_target_retires_on_done_txt_alone(self) -> None:
        for kind in ("CLOSE", "CHART", "DIRECTOR"):
            with self.subTest(kind=kind):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    watch, transcript = self.prepare_self_contained(
                        fixture, process.pid, kind, predecessor=True
                    )
                    workspaces = (
                        "workspace:700 DI20-earlier\n"
                        f"workspace:701 {TARGET}"
                    )

                    result = self.run_retire(
                        fixture, transcript, marker=marker, workspace_list=workspaces
                    )

                    self.assertEqual(
                        result.returncode,
                        0,
                        result.stdout + result.stderr + repr(fixture.cmux_calls()),
                    )
                    self.assertIsNotNone(process.poll(), "retire closed before exit")
                    self.assertEqual(
                        self.typed_calls(fixture),
                        [
                            f"send --workspace {TARGET_WS_UUID} -- /quit",
                            f"send-key --workspace {TARGET_WS_UUID} Enter",
                        ],
                    )
                    self.assertEqual(
                        self.close_calls(fixture),
                        [f"close-workspace --workspace {TARGET_WS_UUID}"],
                    )
                    self.assertIn("live predecessor seats: 1\n", result.stdout)
                    self.assertTrue((watch / f"retired-{TARGET}.txt").is_file())

    def test_self_contained_target_without_done_txt_is_refused(self) -> None:
        for kind in ("CLOSE", "CHART", "DIRECTOR"):
            with self.subTest(kind=kind):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    _, transcript = self.prepare_self_contained(
                        fixture, process.pid, kind, done=None
                    )

                    result = self.run_retire(fixture, transcript, marker=marker)

                    self.assertEqual(self.typed_calls(fixture), [])
                    self.assertIsNone(process.poll(), "refusal stopped the target")
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("launch_seat_retire_no_ack", result.stderr)

    def test_self_contained_target_with_stale_done_txt_is_refused(self) -> None:
        for kind in ("CLOSE", "DIRECTOR"):
            with self.subTest(kind=kind):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    _, transcript = self.prepare_self_contained(
                        fixture, process.pid, kind, done_age=100
                    )

                    result = self.run_retire(fixture, transcript, marker=marker)

                    self.assertEqual(self.typed_calls(fixture), [])
                    self.assertIsNone(process.poll(), "refusal stopped the target")
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("launch_seat_retire_stale_identity", result.stderr)

    def test_roll_target_with_done_txt_still_needs_a_successor(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_self_contained(fixture, process.pid, "ROLL")

            result = self.run_retire(fixture, transcript, marker=marker)

            self.assertEqual(self.typed_calls(fixture), [])
            self.assertIsNone(process.poll(), "refusal stopped the target")
            self.assertEqual(result.returncode, 2)
            self.assertIn("launch_seat_retire_missing_successor", result.stderr)

    def test_retire_refuses_live_pid_without_recorded_session_identity(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(
                fixture, session_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            )
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                process_session_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            )

            self.assertEqual(
                self.typed_calls(fixture),
                [],
                "unproven pid identity allowed /quit to be sent",
            )
            self.assertIsNone(process.poll(), "identity mismatch stopped another process")
            self.assertEqual(result.returncode, 2)
            self.assertIn("launch_seat_retire_process_identity_unproven", result.stderr)
    def test_retire_refuses_wrong_harness_executable_before_typing(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={"PS_EXECUTABLE": "/tmp/unrelated-worker"},
            )

            self.assertEqual(
                self.typed_calls(fixture),
                [],
                "wrong executable carrying the session id received /quit",
            )
            self.assertEqual(
                result.returncode, 2, "wrong harness executable was accepted"
            )
            self.assertIn("launch_seat_retire_process_identity_unproven", result.stderr)
            self.assertIsNone(process.poll())

    def test_retire_refuses_process_birth_outside_launch_window(self) -> None:
        for process_start in (
            "Fri Sep 25 11:57:59 2026",
            "Fri Sep 25 12:00:01 2026",
        ):
            with self.subTest(process_start=process_start):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    _, transcript = self.prepare_retire(fixture, process.pid)

                    result = self.run_retire(
                        fixture,
                        transcript,
                        marker=marker,
                        env_update={"PS_LSTART": process_start},
                    )

                    self.assertEqual(
                        self.typed_calls(fixture),
                        [],
                        "process birth outside the ledger window received /quit",
                    )
                    self.assertEqual(
                        result.returncode, 2, "out-of-window process birth was accepted"
                    )
                    self.assertIn(
                        "launch_seat_retire_process_identity_unproven", result.stderr
                    )
                    self.assertIsNone(process.poll())

    def test_retire_refuses_target_busy_past_idle_bound_without_typing(self) -> None:
        for pane_state in ({"CMUX_BUSY": "1"}, {"CMUX_NOT_IDLE": "1"}):
            with self.subTest(pane_state=pane_state):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    _, transcript = self.prepare_retire(fixture, process.pid)

                    result = self.run_retire(
                        fixture,
                        transcript,
                        marker=marker,
                        env_update=pane_state,
                        timeout=self.BUSY_IDLE_WAIT_RUN_TIMEOUT,
                    )

                    self.assertEqual(
                        self.typed_calls(fixture),
                        [],
                        "busy or non-idle target received queued input",
                    )
                    self.assertEqual(
                        result.returncode, 2, "busy or non-idle target was not refused"
                    )
                    self.assertIn("launch_seat_retire_idle_wait_timeout", result.stderr)
                    self.assertIn("DENIED at retire. Run by hand: !", result.stderr)
                    self.assertIn("safe_send_refused_not_idle", result.stderr)
                    self.assertEqual(fixture.sleeps().count("5"), 8, fixture.sleeps())
                    self.assertEqual(fixture.reads(), 9)
                    self.assertEqual(self.close_calls(fixture), [])
                    self.assertIsNone(process.poll())

    def test_retire_refuses_target_that_turns_busy_after_quit_is_typed(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={"CMUX_BUSY_AFTER_SEND": "1"},
            )

            reads = [
                call for call in fixture.cmux_calls() if call.startswith("read-screen ")
            ]
            self.assertEqual(len(reads), 2, "expected an idle capture then a busy capture")
            self.assertEqual(
                self.typed_calls(fixture),
                [f"send --workspace {TARGET_WS_UUID} -- /quit"],
                "target that turned busy after typing received Enter",
            )
            self.assertEqual(self.close_calls(fixture), [], "busy-after-send target was closed")
            self.assertEqual(result.returncode, 2)
            self.assertIn("launch_seat_retire_stop_refused", result.stderr)
            self.assertIn("safe_send_refused_busy_after_send", result.stderr)
            self.assertIn("typed text left unsubmitted in the input", result.stderr)
            self.assertIn("/quit was typed but not submitted", result.stderr)
            self.assertNotIn("launch_seat_retire_stop_timeout", result.stderr)
            self.assertIsNone(process.poll())

    def test_safe_send_without_require_idle_keeps_its_post_send_check(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            env = os.environ.copy()
            env.update(
                {
                    "CMUX_LOG": str(fixture.cmux_log),
                    "CMUX_STATE": str(fixture.root / "cmux-state"),
                    "CMUX_CLOSED_STATE": str(fixture.root / "cmux-closed"),
                    "CMUX_BUSY_AFTER_SEND": "1",
                }
            )
            result = subprocess.run(
                [
                    str(ROOT / "scripts" / "safe-send.sh"),
                    "--cmux",
                    str(fixture.bin / "cmux"),
                    "workspace:701",
                    "/quit",
                ],
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                self.typed_calls(fixture),
                [
                    "send --workspace workspace:701 -- /quit",
                    "send-key --workspace workspace:701 Enter",
                ],
            )

    def test_retire_accepts_either_dst_fold_for_an_ambiguous_birth_time(self) -> None:
        # 01:29:58 on 2026-11-01 happens twice in Los Angeles: 08:29:58Z (PDT)
        # and 09:29:58Z (PST). Each ledger time below matches only one fold.
        # A September time is unambiguous (PDT only, 12:59:58Z), so reading it
        # as PST (13:59:58Z) must not put it inside the window.
        cases = (
            ("Sun Nov  1 01:29:58 2026", "2026-11-01T08:30:00Z", True),
            ("Sun Nov  1 01:29:58 2026", "2026-11-01T09:30:00Z", True),
            ("Sun Nov  1 01:20:00 2026", "2026-11-01T08:30:00Z", False),
            ("Fri Sep 25 05:59:58 2026", "2026-09-25T14:00:00Z", False),
        )
        for process_start, launched, accepted in cases:
            with self.subTest(process_start=process_start, launched=launched):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    _, transcript = self.prepare_retire(fixture, process.pid)
                    ledger = fixture.scratch / "launch-ledger.tsv"
                    rows = ledger.read_text(encoding="utf-8").splitlines()
                    for index, line in enumerate(rows):
                        fields = line.split("\t")
                        if fields[7] == "workspace:701":
                            fields[0] = launched
                            rows[index] = "\t".join(fields)
                    ledger.write_text("\n".join(rows) + "\n", encoding="utf-8")

                    result = self.run_retire(
                        fixture,
                        transcript,
                        marker=marker,
                        env_update={
                            "PS_LSTART": process_start,
                            "TZ": "America/Los_Angeles",
                        },
                    )

                    if accepted:
                        self.assertNotIn(
                            "launch_seat_retire_process_identity_unproven",
                            result.stderr,
                            "a birth time valid in one DST fold was refused",
                        )
                        self.assertIn(
                            f"send --workspace {TARGET_WS_UUID} -- /quit",
                            self.typed_calls(fixture),
                            result.stderr,
                        )
                    else:
                        self.assertEqual(
                            self.typed_calls(fixture),
                            [],
                            "birth time outside the window in both folds received /quit",
                        )
                        self.assertEqual(result.returncode, 2)
                        self.assertIn(
                            "launch_seat_retire_process_identity_unproven", result.stderr
                        )
                        self.assertIsNone(process.poll())

    def test_retire_honors_safe_send_permission_prompt_refusal(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={"CMUX_PROMPT": "1"},
            )

            self.assertEqual(result.returncode, 2)
            self.assertIn("launch_seat_retire_stop_refused", result.stderr)
            self.assertIn("safe_send_refused_prompt", result.stderr)
            self.assertEqual(
                self.typed_calls(fixture),
                [],
                "visible permission prompt received text or Enter",
            )
            self.assertEqual(self.close_calls(fixture), [])
            self.assertNotIn("5", fixture.sleeps(), "a visible prompt was waited on")

    def test_retire_sends_quit_waits_for_exit_and_counts_live_predecessors(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(
                fixture, process.pid, predecessor=True
            )
            workspaces = (
                "workspace:700 DI20-earlier\n"
                f"workspace:701 {TARGET}\n"
                f"workspace:702 {SUCCESSOR}"
            )

            result = self.run_retire(
                fixture, transcript, marker=marker, workspace_list=workspaces
            )

            self.assertEqual(
                result.returncode,
                0,
                result.stdout + result.stderr + repr(fixture.cmux_calls()),
            )
            self.assertIsNotNone(
                process.poll(),
                "retire closed before the target exited\n" + result.stderr,
            )
            self.assertEqual(
                self.typed_calls(fixture),
                [
                    f"send --workspace {TARGET_WS_UUID} -- /quit",
                    f"send-key --workspace {TARGET_WS_UUID} Enter",
                ],
            )
            self.assertEqual(
                self.close_calls(fixture),
                [f"close-workspace --workspace {TARGET_WS_UUID}"],
            )
            self.assertIn(f"close-workspace --workspace {TARGET_WS_UUID}", result.stdout)
            self.assertIn("live predecessor seats: 1\n", result.stdout)
            self.assertTrue((watch / f"retired-{TARGET}.txt").is_file())

    def test_retire_force_retry_requires_verified_exit(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={"CMUX_CLOSE_CONFIRM": "1"},
            )

            self.assertEqual(
                self.close_calls(fixture),
                [
                    f"close-workspace --workspace {TARGET_WS_UUID}",
                    f"close-workspace --workspace {TARGET_WS_UUID} --force",
                ],
                "confirmation retry was not gated on the verified exit state",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIsNotNone(process.poll(), "force close ran before verified exit")

    def test_retire_wait_timeout_never_closes_or_forces(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={"CMUX_NO_EXIT": "1", "CMUX_CLOSE_CONFIRM": "1"},
            )

            self.assertEqual(
                self.close_calls(fixture),
                [],
                "wait timeout reached plain or force close",
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("launch_seat_retire_stop_timeout", result.stderr)
            self.assertIn(
                "DENIED at retire. Run by hand: !", result.stderr
            )
            self.assertIsNone(process.poll())
            self.assertIn(
                "a /quit may be queued in the target pane", result.stderr
            )


    def run_accept_handoff_to_exit_timeout(
        self, dialog: str | None
    ) -> tuple[subprocess.CompletedProcess[str], LifecycleFixture, Path]:
        temp, fixture = self.fixture()
        self.addCleanup(temp.cleanup)
        process, marker = self.start_target(fixture)
        _, transcript = self.prepare_retire(fixture, process.pid, ack=False)
        env_update = {"CMUX_NO_EXIT": "1", "CMUX_ACK_PROBE": str(fixture.scratch / "seat-lifecycle.tsv")}
        if dialog is not None:
            env_update["CMUX_DIALOG_FILE"] = str(PANE_FIXTURES / dialog)
        result = self.run_retire(
            fixture, transcript, marker=marker, command="accept-handoff", env_update=env_update
        )
        self.assertIsNone(process.poll(), "the predecessor exited")
        return result, fixture, process

    def test_accept_handoff_names_background_work_when_the_exit_wait_times_out_on_the_exit_dialog(self) -> None:
        result, fixture, _ = self.run_accept_handoff_to_exit_timeout("exit-background-work.txt")

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("launch_seat_retire_background_work", result.stderr)
        self.assertNotIn("launch_seat_retire_stop_timeout", result.stderr)
        self.assertIn("DENIED at retire. Run by hand: !", result.stderr)
        self.assertIn(f"close-workspace --workspace {TARGET_WS_UUID}", result.stderr)
        self.assertIn("background work is running in the predecessor", result.stderr)
        self.assertIn("confirming its exit dialog would stop it", result.stderr)
        # The warning comes before the close command it is about.
        self.assertIn("WARNING: background work is running in the predecessor", result.stderr)
        self.assertLess(
            result.stderr.index("WARNING: background work is running in the predecessor"),
            result.stderr.index("DENIED at retire. Run by hand: !"),
            result.stderr,
        )
        self.assertIn("let the background work finish, or stop it deliberately", result.stderr)
        self.assertEqual(self.quit_sent_rows(fixture), [TARGET], "/quit was typed, so the row exists")
        # It never answers the dialog: one /quit and one Enter, nothing after.
        self.assertEqual(
            self.typed_calls(fixture),
            [
                f"send --workspace {TARGET_WS_UUID} -- /quit",
                f"send-key --workspace {TARGET_WS_UUID} Enter",
            ],
        )
        self.assertEqual(self.close_calls(fixture), [])

    def test_accept_handoff_keeps_stop_timeout_on_any_pane_that_is_not_the_exit_dialog(self) -> None:
        for dialog in (None, "exit-background-work-partial.txt", "trust-dialog.txt"):
            with self.subTest(dialog=dialog):
                result, fixture, _ = self.run_accept_handoff_to_exit_timeout(dialog)

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("launch_seat_retire_stop_timeout", result.stderr)
                self.assertNotIn("launch_seat_retire_background_work", result.stderr)
                self.assertEqual(self.close_calls(fixture), [])

    # --- QX18: design seats, the incomplete launch row, the exit dialog -----

    def prepare_design(
        self,
        fixture: LifecycleFixture,
        pid: int,
        *,
        done: str | None = "DONE design final\n",
        done_age: int = 0,
        column12: str = "design",
    ) -> tuple[Path, Path]:
        """A ROLL launch row whose launch-ledger column 12 is `column12`, with
        no ack and no later launch row: a design seat when it is `design`."""
        watch, transcript = self.prepare_self_contained(
            fixture, pid, "ROLL", done=done, done_age=done_age
        )
        ledger = fixture.scratch / "launch-ledger.tsv"
        rows = ledger.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(rows):
            fields = line.split("\t")
            if fields[7] == "workspace:701":
                fields[11] = column12
                rows[index] = "\t".join(fields)
        ledger.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return watch, transcript

    def test_a_design_launch_row_retires_on_an_eligible_done_txt(self) -> None:
        # (f) Mutation: drop the design branch, and this refuses missing_successor.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_design(fixture, process.pid)

            result = self.run_retire(
                fixture, transcript, marker=marker, workspace_list=f"workspace:701 {TARGET}"
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("launch_seat_retire_missing_successor", result.stderr)
            self.assertIsNotNone(process.poll(), "retire closed before exit")
            self.assertEqual(
                self.typed_calls(fixture),
                [
                    f"send --workspace {TARGET_WS_UUID} -- /quit",
                    f"send-key --workspace {TARGET_WS_UUID} Enter",
                ],
            )
            self.assertEqual(
                self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
            )
            self.assertIn(f"retired {TARGET} watcher=", result.stdout)

            self.assertTrue((watch / f"retired-{TARGET}.txt").is_file())

    def write_reused_watcher_ps(self, fixture: LifecycleFixture, watcher_pid: int) -> Path:
        """ps: seat identity as retire-ps, watcher pid present but not a watcher."""
        path = fixture.bin / "retire-ps-reused-watcher"
        path.write_text(
            "#!/bin/sh\n"
            'pid=""\n'
            'if [ "${1-}" = -ww ]; then pid="${3-}"; else pid="${2-}"; fi\n'
            'if [ "${PS_HANG:-}" = 1 ]; then exec /bin/sleep 600; fi\n'
            'if [ -n "${PS_WATCHER_PID:-}" ] && [ "$pid" = "$PS_WATCHER_PID" ]; then\n'
            '  case "$*" in\n'
            '    *"-o command="*) printf "python3 -c import time; time.sleep(30)\\n" ;;\n'
            '    *"-o lstart="*) printf "%s\\n" "${PS_LSTART:-Fri Sep 25 11:59:58 2026}" ;;\n'
            "  esac\n"
            "  exit 0\n"
            "fi\n"
            '[ -n "${PS_TARGET_PID:-}" ] && [ "$pid" = "$PS_TARGET_PID" ] || exit 1\n'
            "reused=0\n"
            '[ -z "${PS_REUSE_FILE:-}" ] || [ ! -e "$PS_REUSE_FILE" ] || reused=1\n'
            '[ "$reused" = 1 ] || [ ! -e "${PS_REAPED_FILE:-/nonexistent}" ] || exit 1\n'
            'session="${PS_SESSION_ID:-}"\n'
            'if [ "$reused" = 1 ] || { [ -n "${PS_SWAP_FILE:-}" ] && [ -e "$PS_SWAP_FILE" ]; }; then\n'
            "  session=aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa\n"
            "fi\n"
            'case "$*" in\n'
            '  *"-o command="*)\n'
            '    printf "%s --model claude-opus-5 --session-id %s\\n" "${PS_EXECUTABLE:-claude}" "$session"\n'
            "    ;;\n"
            '  *"-o lstart="*) printf "%s\\n" "${PS_LSTART:-Fri Sep 25 11:59:58 2026}" ;;\n'
            "esac\n",
            encoding="utf-8",
        )
        path.chmod(0o755)
        return path

    def assert_hand_run_close(
        self,
        stderr: str,
        *,
        uuid: str,
        force: bool,
        short_ref: str = "workspace:701",
    ) -> None:
        """I2: the hand-run close line is the recorded UUID, --force iff live."""
        lines = stderr.splitlines()
        close_lines = [
            line
            for line in lines
            if "close-workspace --workspace" in line or "close-surface --surface" in line
        ]
        self.assertEqual(len(close_lines), 1, stderr)
        close = close_lines[0]
        self.assertIn(uuid, close)
        self.assertNotIn(f"--workspace {short_ref}", close)
        if force:
            self.assertIn("--force", close)
        else:
            self.assertNotIn("--force", close)

    def test_a_design_seat_with_matching_rows_and_a_reused_watcher_pid_retires(self) -> None:
        # DESIGN-SEAT-RETIRE1 (b): lifecycle and launch-ledger agree; no successor;
        # eligible done.txt; the recorded watcher pid is live but is not the
        # watcher. Mutation: keep refusing that live pid as stale_identity.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            helper = self.start_helper("reused-watcher")
            watch, transcript = self.prepare_design(fixture, process.pid)
            lifecycle = fixture.scratch / "seat-lifecycle.tsv"
            rows = lifecycle.read_text(encoding="utf-8").splitlines()
            for index, line in enumerate(rows):
                fields = line.split("\t")
                if fields[1] == "watch" and fields[2] == TARGET:
                    fields[7] = str(helper.pid)
                    rows[index] = "\t".join(fields)
            lifecycle.write_text("\n".join(rows) + "\n", encoding="utf-8")
            (watch / "watcher.pid").write_text(f"{helper.pid}\n", encoding="utf-8")
            ps = self.write_reused_watcher_ps(fixture, helper.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "LAUNCH_SEAT_PS": str(ps),
                    "PS_WATCHER_PID": str(helper.pid),
                },
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("launch_seat_retire_stale_identity", result.stderr)
            self.assertEqual(
                self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
            )
            self.assertIsNotNone(process.poll(), "retire closed before exit")
            self.assertIn(f"retired {TARGET} watcher=dead", result.stdout)

    def test_a_design_seat_no_ack_prints_the_uuid_close_line(self) -> None:
        # DESIGN-SEAT-RETIRE1 (c) + I2: a retire refusal prints the recorded
        # UUID close, --force while the seat pid is live, never the short ref.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_design(fixture, process.pid, done=None)

            result = self.run_retire(fixture, transcript, marker=marker)

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_no_ack", result.stderr)
            self.assert_hand_run_close(result.stderr, uuid=TARGET_WS_UUID, force=True)
            self.assertEqual(self.close_calls(fixture), [])
            self.assertIsNone(process.poll(), "refusal stopped the target")

    def test_matching_row_stale_identity_prints_the_uuid_close_line(self) -> None:
        # DESIGN-SEAT-RETIRE1 (c): the join-mismatch stale_identity (ledger
        # workspace disagrees) still names the recorded UUID close.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_design(fixture, process.pid)
            ledger = fixture.scratch / "launch-ledger.tsv"
            rows = ledger.read_text(encoding="utf-8").splitlines()
            for index, line in enumerate(rows):
                fields = line.split("\t")
                if fields[7] == "workspace:701":
                    fields[8] = "1"
                    rows[index] = "\t".join(fields)
            ledger.write_text("\n".join(rows) + "\n", encoding="utf-8")

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={"PS_TARGET_PID": str(process.pid)},
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(
                self.refusal_tokens(result.stderr), ["launch_seat_retire_stale_identity"]
            )
            self.assert_hand_run_close(result.stderr, uuid=TARGET_WS_UUID, force=True)
            self.assertEqual(self.close_calls(fixture), [])
            self.assertIsNone(process.poll())

    def test_retire_without_a_recorded_workspace_id_names_no_close_line(self) -> None:
        # DESIGN-SEAT-RETIRE1 (c) fail-closed: no UUID, no guessed close.
        temp, fixture = self.fixture()
        with temp:
            result = fixture.run("retire")

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("MANUAL CLOSE unavailable", result.stderr)
            self.assertNotIn("close-workspace --workspace workspace:", result.stderr)
            self.assertNotIn("close-surface --surface surface:", result.stderr)

    def test_planted_launch_scratch_done_txt_is_not_the_ack(self) -> None:
        # I1: done.txt in the launch scratch (the --scratch a supervisor fills)
        # is seat-writable derived state, not the watcher scratch retire reads.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_design(fixture, process.pid, done=None)
            (fixture.scratch / "done.txt").write_text("DONE planted\n", encoding="utf-8")
            stamp = transcript.stat().st_mtime + 1
            os.utime(fixture.scratch / "done.txt", (stamp, stamp))

            result = self.run_retire(fixture, transcript, marker=marker)

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_no_ack", result.stderr)
            self.assertFalse((watch / "done.txt").exists())
            self.assertEqual(self.close_calls(fixture), [])
            self.assertIsNone(process.poll())

    def test_no_ack_refusal_rerun_neither_closes_nor_writes_a_receipt(self) -> None:
        # I3: stop after the no_ack refusal and rerun; still refused, nothing closed.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_design(fixture, process.pid, done=None)

            first = self.run_retire(fixture, transcript, marker=marker)
            self.assertEqual(first.returncode, 2, first.stdout + first.stderr)
            self.assertIn("launch_seat_retire_no_ack", first.stderr)
            self.assertEqual(self.close_calls(fixture), [])

            second = self.run_retire(fixture, transcript, marker=marker)
            self.assertEqual(second.returncode, 2, second.stdout + second.stderr)
            self.assertIn("launch_seat_retire_no_ack", second.stderr)
            self.assertEqual(self.close_calls(fixture), [])
            self.assertFalse((watch / f"retired-{TARGET}.txt").exists())
            self.assertIsNone(process.poll())

    def write_counting_ps(
        self, fixture: LifecycleFixture, hang_from: int
    ) -> dict[str, str]:
        """ps wrapper: answers like retire-ps, but the Nth and later `-o pid=`
        probes hang, each logging HANG. Returns the env that selects it."""
        log = fixture.root / "ps-hang.log"
        count = fixture.root / "ps-probe.count"
        path = fixture.bin / "counting-ps"
        path.write_text(
            "#!/bin/sh\n"
            'case "$*" in\n'
            '  *"-o pid="*)\n'
            '    n=$(cat "$PS_COUNT" 2>/dev/null || echo 0)\n'
            "    n=$((n + 1))\n"
            '    echo "$n" >"$PS_COUNT"\n'
            '    if [ "$n" -ge "$PS_HANG_FROM" ]; then\n'
            '      echo HANG >>"$PS_LOG"\n'
            "      exec /bin/sleep 600\n"
            "    fi\n"
            "    ;;\n"
            "esac\n"
            'exec "$RETIRE_PS_REAL" "$@"\n',
            encoding="utf-8",
        )
        path.chmod(0o755)
        return {
            "LAUNCH_SEAT_PS": str(path),
            "RETIRE_PS_REAL": str(fixture.bin / "retire-ps"),
            "PS_LOG": str(log),
            "PS_COUNT": str(count),
            "PS_HANG_FROM": str(hang_from),
        }

    @staticmethod
    def denied_line(stderr: str) -> str:
        lines = [
            line
            for line in stderr.splitlines()
            if line.startswith("DENIED at retire. Run by hand: !")
        ]
        assert len(lines) == 1, stderr
        return lines[0]

    def test_a_live_pid_refusal_through_the_denied_line_names_force(self) -> None:
        # DESIGN-SEAT-RETIRE1 (c): retire_refuse_with_close appends --force to
        # the hand-run close when the recorded pid is running. Mutation: drop
        # the --force append in retire_refuse_with_close.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(
                fixture, session_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            )
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                process_session_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_process_identity_unproven", result.stderr)
            denied = self.denied_line(result.stderr)
            self.assertTrue(
                denied.endswith(f"close-workspace --workspace {TARGET_WS_UUID} --force"), denied
            )
            self.assertEqual(self.close_calls(fixture), [])
            self.assertIsNone(process.poll())

    def test_a_refusal_when_ps_cannot_answer_prints_the_plain_close_and_a_force_note(self) -> None:
        # DESIGN-SEAT-RETIRE1 (c): an unknown pid state prints the plain close
        # and says --force is needed if cmux refuses on a running process.
        # Mutation: treat an unknown pid state as running (always --force).
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture, transcript, marker=marker, env_update={"PS_UNKNOWN": "1"}
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_process_state_unknown", result.stderr)
            denied = self.denied_line(result.stderr)
            self.assertTrue(denied.endswith(f"--workspace {TARGET_WS_UUID}"), denied)
            self.assertNotIn("--force", denied)
            notes = [
                line
                for line in result.stderr.splitlines()
                if line.startswith("note: ps could not say")
            ]
            self.assertEqual(len(notes), 1, result.stderr)
            self.assertIn("--force", notes[0])
            self.assertEqual(self.close_calls(fixture), [])
            self.assertIsNone(process.poll())

    def test_a_missing_successor_launch_after_an_ack_prints_the_uuid_close_line(self) -> None:
        # DESIGN-SEAT-RETIRE1 (c): find_successor_launch refuses from inside a
        # helper, after the target is parsed; that refusal ends with the UUID
        # close (--force, the seat pid is live), never the short ref.
        # Mutation: drop the refuse_close_hook line in retire_command.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(
                fixture, process.pid, successor=False, ack=True
            )

            result = self.run_retire(fixture, transcript, marker=marker)

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(
                self.refusal_tokens(result.stderr), ["launch_seat_retire_missing_successor"]
            )
            self.assert_hand_run_close(result.stderr, uuid=TARGET_WS_UUID, force=True)
            self.assertEqual(self.close_calls(fixture), [])
            self.assertEqual(self.typed_calls(fixture), [])
            self.assertIsNone(process.poll())

    def test_a_refusal_with_a_hanging_ps_ends_at_the_gate_deadline_with_the_plain_close(
        self,
    ) -> None:
        # Slow (about 15 s): the pid-state read behind a no_ack refusal never
        # answers. It runs under a gate deadline, so the refusal ends there with
        # the plain close and a --force note. Mutation: drop the deadline start
        # in retire_refusal_pid_state, and retire hangs on ps.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_design(fixture, process.pid, done=None)
            env = self.write_counting_ps(fixture, hang_from=1)

            began = time.monotonic()
            try:
                result = self.run_retire(
                    fixture,
                    transcript,
                    marker=marker,
                    env_update=env,
                    timeout=self.NEVER_ARMED_STALL_SECONDS,
                )
            except subprocess.TimeoutExpired:
                self.fail(
                    f"retire was still running {self.NEVER_ARMED_STALL_SECONDS}s after "
                    "a no_ack refusal; its pid-state read is unbounded"
                )
            elapsed = time.monotonic() - began

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_no_ack", result.stderr)
            self.assertLess(elapsed, self.NEVER_ARMED_GATE_SECONDS + self.NEVER_ARMED_GATE_MARGIN)
            self.assertEqual(Path(env["PS_LOG"]).read_text(encoding="utf-8").count("HANG"), 1)
            close = [line for line in result.stderr.splitlines() if "close-workspace" in line]
            self.assertEqual(len(close), 1, result.stderr)
            self.assertNotIn("--force", close[0])
            self.assertIn("note: ps could not say", result.stderr)
            self.assertEqual(self.close_calls(fixture), [])
            self.assertIsNone(process.poll())

    def test_an_idle_wait_timeout_from_a_hanging_ps_does_not_ask_ps_again(self) -> None:
        # Slow (about 40 s): ps hangs from the second idle-wait poll, so the
        # phase ends at its deadline. The refusal that follows reports the pid
        # as unknown without another ps read. Mutation: ignore
        # retire_phase_timed_out in retire_refusal_pid_state, and the refusal
        # reads ps again (a second HANG, 15 s later).
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)
            env = self.write_counting_ps(fixture, hang_from=3)
            env["CMUX_BUSY"] = "1"

            try:
                result = self.run_retire(
                    fixture, transcript, marker=marker, env_update=env, timeout=90
                )
            except subprocess.TimeoutExpired:
                self.fail("retire was still running 90s after a hung ps in the idle wait")

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_idle_wait_timeout", result.stderr)
            self.assertEqual(Path(env["PS_LOG"]).read_text(encoding="utf-8").count("HANG"), 1)
            denied = self.denied_line(result.stderr)
            self.assertNotIn("--force", denied)
            self.assertIn("note: ps could not say", result.stderr)
            self.assertEqual(self.close_calls(fixture), [])
            self.assertEqual(self.typed_calls(fixture), [])
            self.assertIsNone(process.poll())

    def test_an_idle_wait_deadline_that_stops_safe_send_does_not_ask_ps_again(self) -> None:
        # Slow (about 40 s): the pane read hangs, so safe-send is stopped at the
        # idle-wait deadline (exit 124). The refusal that follows reports the
        # pid as unknown without another ps read. Mutation: drop the timeout
        # flag in retire_end_phase, and the refusal reads ps again (a HANG).
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)
            env = self.write_counting_ps(fixture, hang_from=3)
            env["CMUX_READ_HANG"] = "1"

            try:
                result = self.run_retire(
                    fixture, transcript, marker=marker, env_update=env, timeout=90
                )
            except subprocess.TimeoutExpired:
                self.fail("retire was still running 90s after a hung pane read")

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_idle_wait_timeout", result.stderr)
            self.assertIn("safe-send was stopped at the deadline", result.stderr)
            self.assertFalse(
                Path(env["PS_LOG"]).exists(),
                "the refusal asked ps again after the idle-wait deadline passed",
            )
            denied = self.denied_line(result.stderr)
            self.assertNotIn("--force", denied)
            self.assertIn("note: ps could not say", result.stderr)
            self.assertEqual(self.close_calls(fixture), [])
            self.assertEqual(self.typed_calls(fixture), [])
            self.assertIsNone(process.poll())

    def test_a_design_launch_row_without_done_txt_refuses_no_ack(self) -> None:
        # (g) Mutation: let the design branch skip the done.txt check.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_design(fixture, process.pid, done=None)

            result = self.run_retire(fixture, transcript, marker=marker)

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_no_ack", result.stderr)
            self.assertEqual(self.typed_calls(fixture), [])
            self.assertEqual(self.close_calls(fixture), [])
            self.assertIsNone(process.poll(), "refusal stopped the target")

    def test_a_design_launch_row_with_done_txt_older_than_the_transcript_refuses_stale_identity(
        self,
    ) -> None:
        # (g) Mutation: let the design branch skip the done.txt check.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_design(fixture, process.pid, done_age=100)

            result = self.run_retire(fixture, transcript, marker=marker)

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stale_identity", result.stderr)
            self.assertEqual(self.typed_calls(fixture), [])
            self.assertIsNone(process.poll(), "refusal stopped the target")

    def test_a_roll_launch_row_that_is_not_design_still_needs_a_successor(self) -> None:
        # (h) Mutation: treat every ROLL row as self-contained.
        for column12 in ("-", "200000", "Design", "design-x"):
            with self.subTest(column12=column12):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    _, transcript = self.prepare_design(fixture, process.pid, column12=column12)

                    result = self.run_retire(fixture, transcript, marker=marker)

                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("launch_seat_retire_missing_successor", result.stderr)
                    self.assertEqual(self.typed_calls(fixture), [])
                    self.assertIsNone(process.poll(), "refusal stopped the target")

    @staticmethod
    def add_ledger_status(fixture: LifecycleFixture, workspace: str, pid: str, status: str) -> None:
        """A later launch-ledger status row for one launch identity, as
        launch_exit_guard writes it."""
        with (fixture.scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as ledger:
            ledger.write(
                "\t".join(
                    [
                        STAMP, "ROLL", "claude", "claude-opus-5", "high", "/tmp/DI20-worktree",
                        "/tmp/DI20-brief", workspace, pid, status, "-", "-",
                    ]
                )
                + "\n"
            )

    def test_an_incomplete_launch_of_a_live_seat_is_resolved_by_retire(self) -> None:
        # (c) The rows a launch now writes when its pointer send fails on a live
        # seat: one `launched` row and one lifecycle `launch` row as soon as the
        # pid is known, then launch_exit_guard's watch_unarmed_unverified, and
        # no watch row. Retire finds the launch row and never reports a missing
        # launch row or a stale identity.
        for listed, expected in (
            (False, f"retired {TARGET} watcher=never-armed\n"),
            (True, "launch_seat_retire_missing_transcript"),
        ):
            with self.subTest(workspace_listed=listed):
                temp, fixture = self.fixture()
                with temp:
                    fixture.add_launch(TARGET, "workspace:701", "7001")
                    self.add_ledger_status(fixture, "workspace:701", "7001", "watch_unarmed_unverified")

                    # The fixture's pid 7001 has exited: retire reads the
                    # recorded pid before it reports a never-armed seat
                    # retired, and the stub answers absent where the real ps
                    # would answer for whatever process holds 7001.
                    result = fixture.run(
                        "retire",
                        workspace_list=f"workspace:701 {TARGET}" if listed else "workspace:9 other",
                        env_update={"LAUNCH_SEAT_PS": str(fixture.bin / "retire-ps")},
                        explicit_cmux=True,
                    )

                    for refusal in (
                        "launch_seat_lifecycle_launch_missing",
                        "launch_seat_retire_stale_identity",
                    ):
                        self.assertNotIn(refusal, result.stderr)
                    if listed:
                        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                        self.assertEqual(result.stderr.splitlines()[0], expected)
                    else:
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertTrue(result.stdout.startswith(expected), result.stdout)
                    self.assertEqual(self.typed_calls(fixture), [])
                    self.assertEqual(self.close_calls(fixture), [])

    def test_a_refused_launch_of_a_dead_seat_stays_hidden_from_retire(self) -> None:
        # (d) A dead seat's launch ends launch_refused: its one launch row is
        # hidden, so retire reports no launch row, as it did before the row
        # moved earlier.
        temp, fixture = self.fixture()
        with temp:
            fixture.add_launch(TARGET, "workspace:701", "7001")
            self.add_ledger_status(fixture, "workspace:701", "7001", "launch_refused")

            result = fixture.run("retire", workspace_list="workspace:9 other", explicit_cmux=True)

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(result.stderr.splitlines()[0], "launch_seat_lifecycle_launch_missing")

    # --- RETIRE-NEVER-ARMED1: a never-armed seat is retired only when its
    # workspace is gone and its recorded pid is provably gone --------------
    # No watch row, the workspace absent from the cmux list: retire reads the
    # recorded pid (retire_pid_state) under one bounded gate deadline. Only
    # absent prints `retired <label> watcher=never-armed`; present, unknown or
    # a stalled read refuses launch_seat_retire_missing_transcript.

    # The gate deadline the never-armed branch runs under (RETIRE_GATE_SECONDS
    # in scripts/launch-seat.sh), and the slack a loaded runner gets on top.
    NEVER_ARMED_GATE_SECONDS = 15
    NEVER_ARMED_GATE_MARGIN = 15
    # The stall bound for a hung step: past the gate and its margin, so a run
    # that the gate does not end is killed by the test and reported unbounded.
    NEVER_ARMED_STALL_SECONDS = 45

    def run_never_armed(
        self,
        fixture: LifecycleFixture,
        pid: str,
        *,
        env_update: dict[str, str] | None = None,
        timeout: float = 10,
    ) -> subprocess.CompletedProcess[str]:
        """Retire a launch with no watch row whose workspace is not listed."""
        fixture.add_launch(TARGET, "workspace:701", pid)
        self.add_ledger_status(fixture, "workspace:701", pid, "watch_unarmed_unverified")
        update = {"LAUNCH_SEAT_PS": str(fixture.bin / "retire-ps")}
        update.update(env_update or {})
        return fixture.run(
            "retire",
            workspace_list="workspace:9 other",
            env_update=update,
            explicit_cmux=True,
            timeout=timeout,
        )

    def assert_never_armed_refused(
        self, fixture: LifecycleFixture, result: subprocess.CompletedProcess[str]
    ) -> None:
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 2, output)
        self.assertEqual(
            self.refusal_tokens(result.stderr), ["launch_seat_retire_missing_transcript"], output
        )
        self.assertEqual(
            [line for line in output.splitlines() if "retired" in line],
            [],
            "a never-armed seat that is not provably gone was reported retired",
        )
        self.assertEqual(self.typed_calls(fixture), [])
        self.assertEqual(self.close_calls(fixture), [])

    def run_never_armed_bounded(
        self, fixture: LifecycleFixture, pid: str, env_update: dict[str, str]
    ) -> tuple[subprocess.CompletedProcess[str], float]:
        began = time.monotonic()
        try:
            result = self.run_never_armed(
                fixture, pid, env_update=env_update, timeout=self.NEVER_ARMED_STALL_SECONDS
            )
        except subprocess.TimeoutExpired as error:
            self.fail(
                f"never-armed retire was still running {self.NEVER_ARMED_STALL_SECONDS}s "
                f"after its last step; the step is unbounded ({error.output})"
            )
        return result, time.monotonic() - began

    def test_t5_never_armed_retire_of_a_live_recorded_pid_refuses(self) -> None:
        # (t5) The live-unarmed probe: no watch row, the workspace gone from the
        # cmux list, the recorded seat process alive. Mutation: delete the
        # retire_pid_state call, and the seat is reported retired.
        temp, fixture = self.fixture()
        with temp:
            process, _ = self.start_target(fixture)

            result = self.run_never_armed(
                fixture, str(process.pid), env_update={"PS_TARGET_PID": str(process.pid)}
            )

            self.assert_never_armed_refused(fixture, result)
            self.assertIsNone(process.poll(), "refusal stopped the target")

    def test_t6_never_armed_retire_when_ps_cannot_answer_refuses(self) -> None:
        # (t6) The same with ps failing with output: the pid state is unknown,
        # which is never gone. Mutation: treat unknown as absent.
        temp, fixture = self.fixture()
        with temp:
            result = self.run_never_armed(fixture, "7001", env_update={"PS_UNKNOWN": "1"})

            self.assert_never_armed_refused(fixture, result)

    def test_t7_never_armed_retire_of_a_gone_recorded_pid_is_retired(self) -> None:
        # (t7) The same with the recorded pid gone (ps exits 1 silently): the
        # named terminal state, exit 0. Mutation: refuse an absent pid.
        temp, fixture = self.fixture()
        with temp:
            result = self.run_never_armed(fixture, "7001")

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(
                result.stdout.startswith(f"retired {TARGET} watcher=never-armed\n"), result.stdout
            )
            self.assertEqual(self.refusal_tokens(result.stderr), [])
            self.assertEqual(self.typed_calls(fixture), [])
            self.assertEqual(self.close_calls(fixture), [])

    def test_t8_a_launch_row_without_a_digit_pid_refuses_before_the_never_armed_branch(
        self,
    ) -> None:
        # (t8) A lifecycle launch row whose pid is `-` never reaches the
        # never-armed branch: lifecycle validation refuses it first. This pins
        # existing validation; it guards no line this change adds.
        temp, fixture = self.fixture()
        with temp:
            result = self.run_never_armed(fixture, "-")

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(
                self.refusal_tokens(result.stderr), ["launch_seat_retire_malformed_ledger"]
            )
            self.assertNotIn("retired", result.stdout + result.stderr)
            self.assertEqual(fixture.cmux_calls(), [], "a malformed ledger reached the cmux list")

    def test_t9_never_armed_retire_with_a_hanging_ps_refuses_at_the_gate_deadline(self) -> None:
        # (t9) Slow (about 15 s): ps never answers for the recorded pid. The pid
        # read runs under the gate deadline, so retire refuses when it passes.
        # Mutation: remove the deadline start, and retire hangs on ps.
        temp, fixture = self.fixture()
        with temp:
            result, elapsed = self.run_never_armed_bounded(fixture, "7001", {"PS_HANG": "1"})

            self.assert_never_armed_refused(fixture, result)
            self.assertLess(elapsed, self.NEVER_ARMED_GATE_SECONDS + self.NEVER_ARMED_GATE_MARGIN)

    def test_t10_never_armed_retire_with_a_hanging_workspace_list_refuses_at_the_gate_deadline(
        self,
    ) -> None:
        # (t10) Slow (about 15 s): `cmux workspace list` never answers. The list
        # read runs under the gate deadline, so retire refuses when it passes.
        # Mutation: call "$cmux_bin" workspace list directly again.
        temp, fixture = self.fixture()
        with temp:
            result, elapsed = self.run_never_armed_bounded(
                fixture, "7001", {"CMUX_LIST_HANG": "1"}
            )

            self.assert_never_armed_refused(fixture, result)
            self.assertLess(elapsed, self.NEVER_ARMED_GATE_SECONDS + self.NEVER_ARMED_GATE_MARGIN)
            self.assertEqual(fixture.cmux_calls(), ["workspace list"])

    def test_t11_never_armed_retire_reads_an_unproven_kill_as_a_failed_read(self) -> None:
        # (t11) The bounded runner exits 125 (it killed the step and could not
        # prove its process group empty) for the ps read or for the workspace
        # list. Neither reads as a gone pid or an unlisted workspace. Mutation:
        # treat 125 from the ps read as absent, and the ps case is retired.
        # The `match` cases fail only the listing match (whole_field_present's
        # bounded awk), the workspace list read itself succeeding, with 125 and
        # with a proven timeout's 124: only its exit 1 means "not listed".
        # Mutation: `[ "$listed_status" -eq 1 ]` to `-ne 0`, and the match
        # cases are retired.
        global LAUNCH_SEAT
        original = LAUNCH_SEAT
        for step, status in (
            ("ps", 125),
            ("workspace list", 125),
            ("match", 125),
            ("match", 124),
        ):
            with self.subTest(step=step, status=status):
                temp, fixture = self.fixture()
                with temp:
                    copied = fixture.root / "scripts"
                    (copied / "lib").mkdir(parents=True)
                    shutil.copy2(original, copied / "launch-seat.sh")
                    for name in ("safe-send.sh", "model-selection.sh", "model-identity.sh", "cmux-calls.sh"):
                        shutil.copy2(ROOT / "scripts" / name, copied / name)
                    shutil.copy2(
                        ROOT / "scripts" / "lib" / "sandbox-envelope.sh",
                        copied / "lib" / "sandbox-envelope.sh",
                    )
                    copied_skills = fixture.root / "scripts" / "lanes"
                    copied_skills.mkdir(parents=True)
                    shutil.copy2(
                        ROOT / "scripts" / "lanes" / "spawn_ledger.py",
                        copied_skills / "spawn_ledger.py",
                    )
                    # A runner that answers its clock calls and fails the one
                    # step under test (125 with bounded-run's unproven-kill
                    # line, or 124 for a proven timeout); every other command
                    # runs as it would in time.
                    (copied / "lib" / "bounded-run.py").write_text(
                        "#!/usr/bin/env python3\n"
                        "import os, subprocess, sys, time\n"
                        "if sys.argv[1] == '--deadline-in':\n"
                        "    print(f'{time.monotonic() + 30:.3f}'); raise SystemExit(0)\n"
                        "if sys.argv[1] == '--remaining': print(30); raise SystemExit(0)\n"
                        "command = sys.argv[3:]\n"
                        f"step = {step!r}\n"
                        f"status = {status!r}\n"
                        "if step == 'ps':\n"
                        "    failed = command[:1] == [os.environ['LAUNCH_SEAT_PS']]\n"
                        "elif step == 'match':\n"
                        "    failed = command[:3] == ['awk', '-v', 'expected=workspace:701']\n"
                        "else:\n"
                        "    failed = command[1:3] == ['workspace', 'list']\n"
                        "if failed:\n"
                        "    if status == 125:\n"
                        "        print('bounded-run: kill unproven: fixture', file=sys.stderr)\n"
                        "    raise SystemExit(status)\n"
                        "raise SystemExit(subprocess.run(command).returncode)\n",
                        encoding="utf-8",
                    )
                    LAUNCH_SEAT = copied / "launch-seat.sh"
                    try:
                        result = self.run_never_armed(fixture, "7001")
                    finally:
                        LAUNCH_SEAT = original

                    self.assert_never_armed_refused(fixture, result)

    def run_retire_on_dialog(
        self, dialog: str
    ) -> tuple[subprocess.CompletedProcess[str], LifecycleFixture, subprocess.Popen[str]]:
        """Retire a live target whose pane shows `dialog` once /quit is submitted
        and that never exits."""
        temp, fixture = self.fixture()
        self.addCleanup(temp.cleanup)
        process, marker = self.start_target(fixture)
        _, transcript = self.prepare_retire(fixture, process.pid)
        result = self.run_retire(
            fixture,
            transcript,
            marker=marker,
            env_update={"CMUX_DIALOG_FILE": str(PANE_FIXTURES / dialog), "CMUX_NO_EXIT": "1"},
        )
        return result, fixture, process

    def test_an_exit_dialog_is_never_answered(self) -> None:
        # Retire never answers Claude's exit dialog, whatever it lists. The
        # dialog shows each task's model-written description, cut to 50
        # characters, not its command, so even items that read as log tails
        # are no evidence of what the Enter would stop. One /quit and its
        # Enter, nothing after, and launch_seat_retire_background_work.
        for dialog in (
            "exit-background-work-tail-only.txt",
            "exit-background-work-mixed.txt",
            "exit-background-work.txt",
        ):
            with self.subTest(dialog=dialog):
                result, fixture, process = self.run_retire_on_dialog(dialog)

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(
                    self.refusal_tokens(result.stderr), ["launch_seat_retire_background_work"]
                )
                self.assertIn(
                    "WARNING: background work is running in the predecessor", result.stderr
                )
                self.assertEqual(
                    self.typed_calls(fixture),
                    [
                        f"send --workspace {TARGET_WS_UUID} -- /quit",
                        f"send-key --workspace {TARGET_WS_UUID} Enter",
                    ],
                )
                self.assertEqual(self.close_calls(fixture), [])
                self.assertIsNone(process.poll())

    # --- SEAT-RETIRE-STALE-ID2: 2026-11-23 ROLL successor retire -------------
    # Successor accept-handoff after done.txt, a later packet-final turn, and a
    # director re-arm of the predecessor watcher (watch_command without
    # --ready-file appends a second watch row at launch-seat.sh:4324-4325). The
    # live seat identity (session, transcript device/inode) is unchanged.
    # distinct_watch keys harness, cwd, session, scratch, device, inode — not
    # the watcher pid — so a re-arm of the same seat retires, and a second
    # watch row that names a different session or transcript inode still
    # refuses launch_seat_retire_stale_identity with its site detail.

    WATCH_IDENTITY_DETAIL = "more than one watch identity is recorded for"

    def write_done_then_later_turn(self, watch: Path, transcript: Path) -> None:
        done = watch / "done.txt"
        done.write_text("DONE packet final\n", encoding="utf-8")
        done_stamp = transcript.stat().st_mtime
        os.utime(done, (done_stamp, done_stamp))
        with transcript.open("a", encoding="utf-8") as stream:
            stream.write(
                '{"type":"user","message":{"role":"user","content":"packet final"}}\n'
            )
        later = done_stamp + 100
        os.utime(transcript, (later, later))

    def add_director_rearm_watch_row(
        self,
        fixture: LifecycleFixture,
        watch: Path,
        transcript: Path,
        **watch_fields: str,
    ) -> None:
        metadata = transcript.stat()
        fields = {
            "watcher_pid": "888888",
            "device": str(metadata.st_dev),
            "inode": str(metadata.st_ino),
        }
        fields.update(watch_fields)
        fixture.add_watch(watch, **fields)

    def assert_stale_watch_identity_untouched(
        self,
        result: subprocess.CompletedProcess[str],
        fixture: LifecycleFixture,
        process: subprocess.Popen[str],
    ) -> None:
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(
            "accept-handoff denied: launch_seat_retire_stale_identity", result.stderr
        )
        self.assertIn(f"{self.WATCH_IDENTITY_DETAIL} {TARGET}", result.stderr)
        self.assert_nothing_typed_or_closed(fixture, result)
        self.assertIsNone(process.poll(), "refusal stopped the target")

    def test_roll_successor_accept_handoff_after_packet_final_and_predecessor_rearm_retires(
        self,
    ) -> None:
        # I1: a second watch row that disagrees only in watcher pid, with the
        # live session transcript unchanged, is not proof of a different seat.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(
                fixture, process.pid, successor=True, ack=False
            )
            self.write_done_then_later_turn(watch, transcript)
            self.add_director_rearm_watch_row(fixture, watch, transcript)

            result = self.run_retire(
                fixture, transcript, marker=marker, command="accept-handoff"
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("launch_seat_retire_stale_identity", result.stderr)
            self.assertIn(f"retired {TARGET}", result.stdout)
            self.assertEqual(
                self.typed_calls(fixture),
                [
                    f"send --workspace {TARGET_WS_UUID} -- /quit",
                    f"send-key --workspace {TARGET_WS_UUID} Enter",
                ],
            )
            self.assertEqual(
                self.close_calls(fixture),
                [f"close-workspace --workspace {TARGET_WS_UUID}"],
            )
            self.assertIsNotNone(process.poll(), "retire closed before exit")

    def test_roll_successor_accept_handoff_refuses_two_watch_rows_with_different_sessions(
        self,
    ) -> None:
        # I1: a second watch row that names a different session is a different
        # seat. Mutation: drop session from the distinct_watch key, and this
        # no longer prints the two-watch-identity detail.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(
                fixture, process.pid, successor=True, ack=False
            )
            self.write_done_then_later_turn(watch, transcript)
            self.add_director_rearm_watch_row(
                fixture,
                watch,
                transcript,
                session_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            )

            result = self.run_retire(
                fixture, transcript, marker=marker, command="accept-handoff"
            )

            self.assert_stale_watch_identity_untouched(result, fixture, process)

    def test_roll_successor_accept_handoff_refuses_two_watch_rows_with_different_inodes(
        self,
    ) -> None:
        # I1: a second watch row that names a different transcript inode is a
        # replaced transcript. Mutation: drop inode from the distinct_watch
        # key, and this no longer prints the two-watch-identity detail.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(
                fixture, process.pid, successor=True, ack=False
            )
            self.write_done_then_later_turn(watch, transcript)
            self.add_director_rearm_watch_row(fixture, watch, transcript, inode="999")

            result = self.run_retire(
                fixture, transcript, marker=marker, command="accept-handoff"
            )

            self.assert_stale_watch_identity_untouched(result, fixture, process)


    # --- QX18: a launch that ended refused is no successor and no lasting use --
    # A launch writes its `launched` row as soon as its pid is known, so a
    # launch refused later (pointer, kickoff, watcher or transcript step on a
    # dead seat) leaves `launched` then a refused status.

    REFUSED_LAUNCH_STATUSES = ("launch_refused", "watch_unarmed", "transcript_missing")

    @staticmethod
    def write_fresh_done(watch: Path, transcript: Path) -> None:
        done = watch / "done.txt"
        done.write_text("DONE packet final\n", encoding="utf-8")
        stamp = transcript.stat().st_mtime + 1
        os.utime(done, (stamp, stamp))

    def test_a_later_launch_that_ended_refused_is_no_successor(self) -> None:
        # No ack and an eligible done.txt: a later launch that ended refused
        # proves no successor, so nothing is typed. Mutation: count every later
        # `launched` row in the no-ack path, and /quit is typed.
        for status in self.REFUSED_LAUNCH_STATUSES:
            with self.subTest(status=status):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    watch, transcript = self.prepare_retire(
                        fixture, process.pid, successor=False, ack=False
                    )
                    self.write_fresh_done(watch, transcript)
                    fixture.add_launch(SUCCESSOR, "workspace:702", "7002")
                    self.add_ledger_status(fixture, "workspace:702", "7002", status)

                    result = self.run_retire(fixture, transcript, marker=marker)

                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertEqual(
                        self.refusal_tokens(result.stderr), ["launch_seat_retire_missing_successor"]
                    )
                    self.assertEqual(self.typed_calls(fixture), [])
                    self.assertEqual(self.close_calls(fixture), [])
                    self.assertIsNone(process.poll(), "refusal stopped the target")

    def test_a_later_launch_of_a_live_unarmed_seat_still_counts(self) -> None:
        # The positive twin: a later launch whose seat is live but unarmed is
        # unresolved, not refused, so the no-ack done.txt path still closes.
        for status in ("watch_unarmed_unverified", "watch_unarmed_seat_live", "pointer_unsent"):
            with self.subTest(status=status):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    watch, transcript = self.prepare_retire(
                        fixture, process.pid, successor=False, ack=False
                    )
                    self.write_fresh_done(watch, transcript)
                    fixture.add_launch(SUCCESSOR, "workspace:702", "7002")
                    self.add_ledger_status(fixture, "workspace:702", "7002", status)

                    result = self.run_retire(fixture, transcript, marker=marker)

                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(
                        self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
                    )

    def test_a_successor_launch_refused_during_the_idle_wait_changes_the_evidence(self) -> None:
        # The later launch that qualified the no-ack fallback ends refused while
        # retire polls a busy pane: the evidence changed, so nothing is typed.
        # Mutation: let the later-launch evidence piece read every later
        # `launched` row, and /quit is typed and the workspace closed.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(fixture, process.pid, ack=False)
            self.write_fresh_done(watch, transcript)
            refused = "\\t".join(
                [
                    STAMP, "ROLL", "claude", "claude-opus-5", "high", "/tmp/DI20-worktree",
                    "/tmp/DI20-brief", "workspace:702", "7002", "launch_refused", "-", "-",
                ]
            )

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_BUSY_READS": "1",
                    "CMUX_APPEND_ON_BUSY": f"{fixture.scratch / 'launch-ledger.tsv'}\t{refused}",
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stale_identity", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)

    def retire_after_prior_use(
        self,
        statuses: tuple[str, ...],
        *,
        shared: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], LifecycleFixture, subprocess.Popen[str]]:
        """Retire the target after an earlier launch, of another label, on the
        target's workspace ref (or, with `shared`, on its shared surface),
        whose ledger rows are `launched` and then `statuses`."""
        temp, fixture = self.fixture()
        self.addCleanup(temp.cleanup)
        process, marker = self.start_target(fixture)
        prior_workspace = "workspace:700" if shared else "workspace:701"
        fixture.add_launch("DI20-prior", prior_workspace, "7001")
        if shared:
            lifecycle = fixture.scratch / "seat-lifecycle.tsv"
            rows = lifecycle.read_text(encoding="utf-8").splitlines()
            fields = rows[-1].split("\t")
            fields[8:10] = ["shared", "surface:71"]
            fields[11] = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
            rows[-1] = "\t".join(fields)
            lifecycle.write_text("\n".join(rows) + "\n", encoding="utf-8")
        for status in statuses:
            self.add_ledger_status(fixture, prior_workspace, "7001", status)
        _, transcript = self.prepare_retire(fixture, process.pid, shared=shared)
        env_update = {"PS_TARGET_PID": str(process.pid)}
        if shared:
            env_update["CMUX_SURFACE_LIST_OUTPUT"] = "surface:71 target\nsurface:72 neighbor"
        result = self.run_retire(fixture, transcript, marker=marker, env_update=env_update)
        return result, fixture, process

    def test_a_workspace_ref_reused_after_a_refused_launch_retires(self) -> None:
        # cmux handed the target the short ref of an earlier launch that ended
        # refused: an ordinary retire. Mutation: count every `launched` row on
        # the ref, and this refuses launch_seat_retire_stale_identity.
        for status in self.REFUSED_LAUNCH_STATUSES:
            with self.subTest(status=status):
                result, fixture, process = self.retire_after_prior_use((status,))

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(
                    self.typed_calls(fixture),
                    [
                        f"send --workspace {TARGET_WS_UUID} -- /quit",
                        f"send-key --workspace {TARGET_WS_UUID} Enter",
                    ],
                )
                self.assertEqual(
                    self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
                )
                self.assertIsNotNone(process.poll(), "retire closed before exit")

    def test_a_workspace_ref_with_a_live_or_unresolved_prior_use_still_refuses(self) -> None:
        for statuses in (
            (),
            ("watch_unarmed_unverified",),
            ("watch_unarmed_seat_live",),
            ("pointer_unsent",),
        ):
            with self.subTest(statuses=statuses):
                result, fixture, process = self.retire_after_prior_use(statuses)

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(
                    self.refusal_tokens(result.stderr), ["launch_seat_retire_stale_identity"]
                )
                self.assertEqual(self.typed_calls(fixture), [])
                self.assertEqual(self.close_calls(fixture), [])
                self.assertIsNone(process.poll())

    def test_a_shared_surface_reused_after_a_refused_launch_retires(self) -> None:
        # The shared-surface twin. Mutation: count every shared `launch` row
        # on the surface, and this refuses launch_seat_retire_stale_identity.
        for status in self.REFUSED_LAUNCH_STATUSES:
            with self.subTest(status=status):
                result, fixture, process = self.retire_after_prior_use((status,), shared=True)

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(
                    self.typed_calls(fixture),
                    [
                        f"send --surface {TARGET_SURFACE_UUID} -- /quit",
                        f"send-key --surface {TARGET_SURFACE_UUID} Enter",
                    ],
                )
                self.assertEqual(
                    self.close_calls(fixture), [f"close-surface --surface {TARGET_SURFACE_UUID}"]
                )
                self.assertIsNotNone(process.poll(), "retire closed before exit")

    def test_a_shared_surface_with_a_live_or_unresolved_prior_use_still_refuses(self) -> None:
        for statuses in ((), ("watch_unarmed_unverified",)):
            with self.subTest(statuses=statuses):
                result, fixture, process = self.retire_after_prior_use(statuses, shared=True)

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(
                    self.refusal_tokens(result.stderr), ["launch_seat_retire_stale_identity"]
                )
                self.assertEqual(self.typed_calls(fixture), [])
                self.assertEqual(self.close_calls(fixture), [])
                self.assertIsNone(process.poll())

    # --- QX18 r3: a terminal row pairs with one launch only -----------------
    # A terminal row (launch_refused, watch_unarmed or transcript_missing)
    # hides only the most recent `launched` row above it with the same harness,
    # cwd, workspace and pid, and nothing else. Two launches that share that
    # identity stay two uses: one terminal row hides the later one only.

    def retire_after_one_identity(
        self, steps: tuple[tuple[str, str], ...]
    ) -> tuple[subprocess.CompletedProcess[str], LifecycleFixture, subprocess.Popen[str]]:
        """Retire the target on workspace:701 after `steps` on one earlier
        identity (claude, the fixture cwd, workspace:701, pid 7001). A
        ("launch", label) step appends a `launched` row and its lifecycle
        `launch` row; a ("status", status) step appends that ledger status."""
        temp, fixture = self.fixture()
        self.addCleanup(temp.cleanup)
        process, marker = self.start_target(fixture)
        for step, value in steps:
            if step == "launch":
                fixture.add_launch(value, "workspace:701", "7001")
            else:
                self.add_ledger_status(fixture, "workspace:701", "7001", value)
        _, transcript = self.prepare_retire(fixture, process.pid)
        result = self.run_retire(
            fixture, transcript, marker=marker, env_update={"PS_TARGET_PID": str(process.pid)}
        )
        return result, fixture, process

    def assert_stale_identity_and_untouched(
        self,
        result: subprocess.CompletedProcess[str],
        fixture: LifecycleFixture,
        process: subprocess.Popen[str],
    ) -> None:
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(
            self.refusal_tokens(result.stderr), ["launch_seat_retire_stale_identity"]
        )
        self.assertEqual(self.typed_calls(fixture), [], result.stderr)
        self.assertEqual(self.close_calls(fixture), [], result.stderr)
        self.assertIsNone(process.poll(), "refusal stopped the target")

    def test_one_terminal_row_after_two_launches_of_one_identity_hides_only_the_later(self) -> None:
        # T1 (Sol r2): two earlier launches on the target's ref share harness,
        # cwd, workspace and pid, and one terminal row follows. It hides the
        # later launch only; the first still counts as a use of the ref, so
        # retire refuses as main does, with no /quit and no close. Mutation:
        # key the terminal row by identity alone, so it hides every launch of
        # that identity, and /quit is typed and the target closed.
        for status in self.REFUSED_LAUNCH_STATUSES:
            with self.subTest(status=status):
                result, fixture, process = self.retire_after_one_identity(
                    (
                        ("launch", "DI20-prior-a"),
                        ("launch", "DI20-prior-b"),
                        ("status", status),
                    )
                )

                self.assert_stale_identity_and_untouched(result, fixture, process)

    def test_two_terminal_rows_after_two_launches_of_one_identity_still_refuse(self) -> None:
        # T2: launched A, launched B (one identity), then two terminal rows.
        # Each hides the most recent launch above it, B, so A still counts and
        # retire refuses. Mutation: pair each terminal row with the most recent
        # launch no other terminal row took, so the second hides A, and /quit
        # is typed and the target closed.
        result, fixture, process = self.retire_after_one_identity(
            (
                ("launch", "DI20-prior-a"),
                ("launch", "DI20-prior-b"),
                ("status", "launch_refused"),
                ("status", "watch_unarmed"),
            )
        )

        self.assert_stale_identity_and_untouched(result, fixture, process)

    def test_a_terminal_row_above_its_launch_hides_nothing(self) -> None:
        # T4: a terminal row written before any launch of its identity hides
        # nothing, so the launch below it counts as a use of the ref and retire
        # refuses. Mutation: let a terminal row hide the most recent launch of
        # its identity wherever it sits, and /quit is typed and the target
        # closed.
        result, fixture, process = self.retire_after_one_identity(
            (("status", "launch_refused"), ("launch", "DI20-prior"))
        )

        self.assert_stale_identity_and_untouched(result, fixture, process)

    @staticmethod
    def unrefused_launched_rows(fixture: LifecycleFixture, after: int) -> list[str]:
        """Run the launcher's own UNREFUSED_LAUNCHED_ROWS_AWK program over the
        fixture ledger with -v after=<line>, as retire's later_count and its
        later-launch evidence piece (the first line) do."""
        match = re.search(
            r"^UNREFUSED_LAUNCHED_ROWS_AWK='(.*?)'$",
            LAUNCH_SEAT.read_text(encoding="utf-8"),
            re.M | re.S,
        )
        if match is None:
            raise AssertionError(f"UNREFUSED_LAUNCHED_ROWS_AWK not found in {LAUNCH_SEAT}")
        completed = subprocess.run(
            [
                "awk", "-F", "\t", "-v", f"after={after}", match.group(1),
                str(fixture.scratch / "launch-ledger.tsv"),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return completed.stdout.splitlines()

    def test_a_terminal_row_pairs_with_the_later_of_two_later_launches(self) -> None:
        # T3: the T1 and T2 shapes below the target, on the no-ack done.txt
        # path. Launches A then B share one identity and one or two terminal
        # rows follow: they hide B only, so later_count is 1, the later-launch
        # evidence names A's row, and the retire closes. Mutation: key the
        # terminal row by identity alone, so A is hidden too and retire
        # refuses launch_seat_retire_missing_successor.
        for statuses in (("launch_refused",), ("launch_refused", "watch_unarmed")):
            with self.subTest(statuses=statuses):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    watch, transcript = self.prepare_retire(
                        fixture, process.pid, successor=False, ack=False
                    )
                    self.write_fresh_done(watch, transcript)
                    fixture.add_launch("DI20-later-a", "workspace:702", "7002")
                    fixture.add_launch("DI20-later-b", "workspace:702", "7002")
                    for status in statuses:
                        self.add_ledger_status(fixture, "workspace:702", "7002", status)
                    ledger = (
                        (fixture.scratch / "launch-ledger.tsv")
                        .read_text(encoding="utf-8")
                        .splitlines()
                    )
                    target_line = next(
                        number
                        for number, row in enumerate(ledger, start=1)
                        if row.split("\t")[7] == "workspace:701"
                    )
                    a_line = target_line + 1

                    later = self.unrefused_launched_rows(fixture, target_line)

                    self.assertEqual(later, [f"{a_line}\t{ledger[a_line - 1]}"])

                    result = self.run_retire(fixture, transcript, marker=marker)

                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(
                        self.typed_calls(fixture),
                        [
                            f"send --workspace {TARGET_WS_UUID} -- /quit",
                            f"send-key --workspace {TARGET_WS_UUID} Enter",
                        ],
                    )
                    self.assertEqual(
                        self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
                    )

    @staticmethod
    def quit_sent_rows(fixture: LifecycleFixture) -> list[str]:
        """The labels of every `quit-sent` row in the lifecycle ledger."""
        rows = (fixture.scratch / "seat-lifecycle.tsv").read_text(encoding="utf-8").splitlines()
        return [row.split("\t")[2] for row in rows if row.split("\t")[1] == "quit-sent"]

    def test_accept_handoff_records_quit_sent_once_after_it_typed_quit(self) -> None:
        result, fixture, _ = self.run_accept_handoff_to_exit_timeout(None)

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self.quit_sent_rows(fixture), [TARGET])
        rows = (fixture.scratch / "seat-lifecycle.tsv").read_text(encoding="utf-8").splitlines()
        row = next(r.split("\t") for r in rows if r.split("\t")[1] == "quit-sent")
        self.assertEqual(len(row), 13)
        self.assertEqual(row[3:], ["-"] * 10)

    def test_direct_retire_records_quit_sent_once_after_it_typed_quit(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture, transcript, marker=marker, env_update={"CMUX_NO_EXIT": "1"}
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stop_timeout", result.stderr)
            self.assertEqual(
                self.typed_calls(fixture),
                [
                    f"send --workspace {TARGET_WS_UUID} -- /quit",
                    f"send-key --workspace {TARGET_WS_UUID} Enter",
                ],
            )
            self.assertEqual(self.quit_sent_rows(fixture), [TARGET])

    @staticmethod
    def refusal_tokens(stderr: str) -> list[str]:
        """Every stderr line that is exactly a launch_seat_ refusal token."""
        return [line for line in stderr.splitlines() if re.fullmatch(r"launch_seat_[a-z_]+", line)]

    def test_a_refused_quit_sent_append_still_waits_for_the_exit_then_refuses(self) -> None:
        for command in ("retire", "accept-handoff"):
            with self.subTest(command=command):
                temp, fixture = self.fixture()
                self.addCleanup(temp.cleanup)
                process, marker = self.start_target(fixture)
                _, transcript = self.prepare_retire(fixture, process.pid, ack=command == "retire")
                ledger = fixture.scratch / "seat-lifecycle.tsv"

                result = self.run_retire(
                    fixture,
                    transcript,
                    marker=marker,
                    command=command,
                    env_update={"CMUX_NO_EXIT": "1", "CMUX_SYMLINK_LEDGER_ON_SENDKEY": str(ledger)},
                )

                self.assertTrue(ledger.is_symlink(), "the ledger was not a symlink at the append")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("warning: the quit-sent row for", result.stderr)
                self.assertIn("its watcher keeps pinging", result.stderr)
                # The exit wait ran: only it names the stop timeout, and it is the only token.
                self.assertEqual(self.refusal_tokens(result.stderr), ["launch_seat_retire_stop_timeout"])
                self.assertEqual(self.quit_sent_rows(fixture), [], "a refused append wrote the row")

    def test_a_refused_quit_sent_append_refuses_after_the_exit_with_no_close_and_no_receipt(self) -> None:
        for command in ("retire", "accept-handoff"):
            with self.subTest(command=command):
                temp, fixture = self.fixture()
                self.addCleanup(temp.cleanup)
                process, marker = self.start_target(fixture)
                watch, transcript = self.prepare_retire(fixture, process.pid, ack=command == "retire")
                ledger = fixture.scratch / "seat-lifecycle.tsv"

                result = self.run_retire(
                    fixture,
                    transcript,
                    marker=marker,
                    command=command,
                    env_update={"CMUX_SYMLINK_LEDGER_ON_SENDKEY": str(ledger)},
                )

                self.assertTrue(ledger.is_symlink(), "the ledger was not a symlink at the append")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("warning: the quit-sent row for", result.stderr)
                # The one refusal token is the terminal one, so a first-token parse reads it.
                self.assertEqual(self.refusal_tokens(result.stderr), ["launch_seat_scratch_unsafe"])
                if command == "accept-handoff":
                    # accept-handoff's first-token parse names the terminal refusal.
                    self.assertIn("did not complete in this run (launch_seat_scratch_unsafe)", result.stderr)
                self.assertIn("DENIED at retire. Run by hand: !", result.stderr)
                self.assertEqual(self.close_calls(fixture), [], "the workspace was closed")
                self.assertFalse((watch / f"retired-{TARGET}.txt").exists(), "a receipt was written")
                self.assertNotIn("retired ", result.stdout)
                self.assertEqual(self.quit_sent_rows(fixture), [], "a refused append wrote the row")

    def test_a_retire_that_refuses_before_quit_writes_no_quit_sent_row(self) -> None:
        cases = {
            "visible_prompt": ({"CMUX_PROMPT": "1"}, "launch_seat_retire_stop_refused"),
            "busy_past_the_idle_wait": ({"CMUX_BUSY": "1"}, "launch_seat_retire_idle_wait_timeout"),
            "ps_unreadable": ({"PS_UNKNOWN": "1"}, "launch_seat_retire_process_state_unknown"),
            "send_failed": ({"CMUX_SEND_RC": "1"}, "launch_seat_retire_stop_refused"),
        }
        for name, (env_update, refusal) in cases.items():
            for command in ("retire", "accept-handoff"):
                with self.subTest(case=name, command=command):
                    temp, fixture = self.fixture()
                    self.addCleanup(temp.cleanup)
                    process, marker = self.start_target(fixture)
                    _, transcript = self.prepare_retire(fixture, process.pid, ack=command == "retire")

                    result = self.run_retire(
                        fixture,
                        transcript,
                        marker=marker,
                        command=command,
                        env_update=env_update,
                        timeout=self.BUSY_IDLE_WAIT_RUN_TIMEOUT
                        if name == "busy_past_the_idle_wait"
                        else 10,
                    )

                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn(refusal, result.stderr)
                    self.assertEqual(self.quit_sent_rows(fixture), [], "a refusal before /quit wrote the row")
                    self.assertEqual(self.quit_refused_rows(fixture), [], "a refusal before /quit wrote a lift")

    @contextlib.contextmanager
    def held_reap_write(self):
        """Hold the reap thread at its `seat-reaped` write, after its parent check.

        Yields (at_write, release, written). The write waits for `release` (ten
        seconds at most). The first unlink of a directory removal also sets
        `release` and waits for the write, so a removal that has not waited for
        the reap thread gains an entry after rmtree listed the directory.
        """
        at_write, release, written = threading.Event(), threading.Event(), threading.Event()
        real_touch, real_unlink = Path.touch, os.unlink

        def held_touch(path, *args, **kwargs):
            if path.name == "seat-reaped":
                at_write.set()
                release.wait(10)
            real_touch(path, *args, **kwargs)
            if path.name == "seat-reaped":
                written.set()

        def releasing_unlink(*args, **kwargs):
            if at_write.is_set() and not release.is_set():
                release.set()
                written.wait(5)
            return real_unlink(*args, **kwargs)

        with mock.patch.object(Path, "touch", held_touch), mock.patch("os.unlink", releasing_unlink):
            yield at_write, release, written

    def test_the_directory_is_removed_only_after_the_reap_thread_has_written(self) -> None:
        # The race behind `OSError: [Errno 66] Directory not empty` at teardown: the
        # reap thread passes its parent check, the removal starts, and the thread's
        # write lands part way through it.
        temp, fixture = self.fixture()
        self.addCleanup(temp.cleanup)
        process, _ = self.start_target(fixture)
        with self.held_reap_write() as (at_write, release, written):
            process.terminate()
            process.wait(timeout=5)
            self.assertTrue(at_write.wait(5), "the reap thread never reached its marker write")
            # A removal that waits for the reap thread needs this release; one that
            # does not is released by its own first unlink, inside the removal.
            release_later = threading.Timer(0.5, release.set)
            release_later.start()
            try:
                temp.cleanup()
            finally:
                release_later.cancel()
        self.assertTrue(written.is_set(), "the directory was removed before the reap write landed")
        self.assertFalse(Path(temp.name).exists())

    def test_a_reap_thread_that_does_not_finish_fails_the_cleanup_by_name(self) -> None:
        self.WRITER_STOP_SECONDS = 0.2
        temp, fixture = self.fixture()
        self.addCleanup(temp.cleanup)
        process, _ = self.start_target(fixture)
        with self.held_reap_write() as (at_write, release, written):
            process.terminate()
            process.wait(timeout=5)
            self.assertTrue(at_write.wait(5), "the reap thread never reached its marker write")
            with self.assertRaisesRegex(
                AssertionError, f"reap thread for retire target pid {process.pid} was still running"
            ):
                temp.cleanup()
            self.assertTrue(Path(temp.name).exists(), "the directory was removed under a live writer")
            # The writer that failed to stop stays registered, so the next cleanup
            # retries it: that join waits for the release, then the removal runs.
            self.WRITER_STOP_SECONDS = 5
            release_later = threading.Timer(0.3, release.set)
            release_later.start()
            try:
                temp.cleanup()
            finally:
                release_later.cancel()
        self.assertTrue(written.is_set(), "the directory was removed before the reap write landed")
        self.assertFalse(Path(temp.name).exists())

    def test_a_target_that_does_not_stop_fails_the_cleanup_by_name(self) -> None:
        self.WRITER_STOP_SECONDS = 0.2
        temp, fixture = self.fixture()
        self.addCleanup(temp.cleanup)
        process, _ = self.start_target(fixture)
        # A terminate that does not take effect: the target outlives the wait.
        with mock.patch.object(process, "terminate"):
            with self.assertRaisesRegex(
                AssertionError, f"retire target pid {process.pid} did not stop within"
            ):
                temp.cleanup()
        self.assertTrue(Path(temp.name).exists(), "the directory was removed under a live target")
        # The target was killed, so the retry stops and joins it, then removes the directory.
        self.WRITER_STOP_SECONDS = 5
        temp.cleanup()
        self.assertFalse(Path(temp.name).exists())

    def test_a_ledger_holding_a_quit_sent_row_passes_the_launcher_validator(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)
            fields = ["2026-09-25T12:30:00Z", "quit-sent", TARGET, *["-"] * 10]
            with (fixture.scratch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
                stream.write("\t".join(fields) + "\n")

            result = self.run_retire(fixture, transcript, marker=marker, env_update={"CMUX_PROMPT": "1"})

            self.assertNotIn("launch_seat_retire_malformed_ledger", result.stderr)
            self.assertIn("launch_seat_retire_stop_refused", result.stderr)

    def test_a_quit_sent_row_with_a_filled_column_is_a_malformed_ledger(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)
            fields = ["2026-09-25T12:30:00Z", "quit-sent", TARGET, *["-"] * 7, "somebody", "-", "-"]
            with (fixture.scratch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
                stream.write("\t".join(fields) + "\n")

            result = self.run_retire(fixture, transcript, marker=marker)

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_malformed_ledger", result.stderr)

    @staticmethod
    def quit_refused_rows(fixture: LifecycleFixture) -> list[list[str]]:
        """Every `quit-refused` row of the lifecycle ledger, split into its fields."""
        rows = (fixture.scratch / "seat-lifecycle.tsv").read_text(encoding="utf-8").splitlines()
        return [row.split("\t") for row in rows if row.split("\t")[1] == "quit-refused"]

    def assert_one_quit_refused_row(self, fixture: LifecycleFixture, token: str) -> None:
        rows = self.quit_refused_rows(fixture)
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(len(rows[0]), 13)
        self.assertEqual(rows[0][2:4], [TARGET, token])
        self.assertEqual(rows[0][4:], ["-"] * 9)

    def test_a_stop_timeout_after_quit_writes_one_quit_refused_row(self) -> None:
        for command in ("retire", "accept-handoff"):
            with self.subTest(command=command):
                temp, fixture = self.fixture()
                self.addCleanup(temp.cleanup)
                process, marker = self.start_target(fixture)
                _, transcript = self.prepare_retire(fixture, process.pid, ack=command == "retire")

                result = self.run_retire(
                    fixture, transcript, marker=marker, command=command, env_update={"CMUX_NO_EXIT": "1"}
                )

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(self.refusal_tokens(result.stderr), ["launch_seat_retire_stop_timeout"])
                self.assertEqual(self.quit_sent_rows(fixture), [TARGET])
                self.assert_one_quit_refused_row(fixture, "launch_seat_retire_stop_timeout")

    def test_a_background_work_refusal_after_quit_writes_one_quit_refused_row(self) -> None:
        result, fixture, _ = self.run_accept_handoff_to_exit_timeout("exit-background-work.txt")

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self.refusal_tokens(result.stderr), ["launch_seat_retire_background_work"])
        self.assertEqual(self.quit_sent_rows(fixture), [TARGET])
        self.assert_one_quit_refused_row(fixture, "launch_seat_retire_background_work")

    def test_an_unreadable_ps_after_quit_writes_one_quit_refused_row(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={"PS_UNKNOWN_FILE": str(fixture.root / "cmux-sendkey-seen")},
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(self.refusal_tokens(result.stderr), ["launch_seat_retire_process_state_unknown"])
            process.wait(timeout=5)
            self.assert_one_quit_refused_row(fixture, "launch_seat_retire_process_state_unknown")

    def test_no_close_refusal_lifts_mute(self) -> None:
        # After /quit the cmux listing drops the recorded workspace, so the close
        # gate refuses through retire_bounded_refuse's no-close branch.
        for command in ("retire", "accept-handoff"):
            with self.subTest(command=command):
                temp, fixture = self.fixture()
                self.addCleanup(temp.cleanup)
                process, marker = self.start_target(fixture)
                _, transcript = self.prepare_retire(fixture, process.pid, ack=command == "retire")

                result = self.run_retire(
                    fixture,
                    transcript,
                    marker=marker,
                    command=command,
                    env_update={
                        "CMUX_WORKSPACE_LIST_AFTER_SENDKEY": f"workspace:702 {SUCCESSOR}",
                    },
                )

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                # One distinct refusal token; accept-handoff also repeats it in its
                # own "did not complete" note, retire prints it as a line of its own.
                self.assertEqual(
                    set(re.findall(r"launch_seat_[a-z_]+", result.stderr)),
                    {"launch_seat_retire_unresolved_workspace"},
                )
                if command == "retire":
                    self.assertEqual(
                        self.refusal_tokens(result.stderr), ["launch_seat_retire_unresolved_workspace"]
                    )
                self.assertEqual(self.quit_sent_rows(fixture), [TARGET])
                self.assertEqual(self.close_calls(fixture), [])
                self.assert_one_quit_refused_row(fixture, "launch_seat_retire_unresolved_workspace")

    def test_a_scratch_unsafe_refusal_after_the_exit_wait_keeps_one_token_when_no_row_can_be_written(
        self,
    ) -> None:
        # The ledger is a symlink from the /quit on, so the quit-sent append and the
        # quit-refused append both fail: no row, and still exactly one terminal token.
        for command in ("retire", "accept-handoff"):
            with self.subTest(command=command):
                temp, fixture = self.fixture()
                self.addCleanup(temp.cleanup)
                process, marker = self.start_target(fixture)
                _, transcript = self.prepare_retire(fixture, process.pid, ack=command == "retire")
                ledger = fixture.scratch / "seat-lifecycle.tsv"

                result = self.run_retire(
                    fixture,
                    transcript,
                    marker=marker,
                    command=command,
                    env_update={"CMUX_SYMLINK_LEDGER_ON_SENDKEY": str(ledger)},
                )

                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.refusal_tokens(result.stderr), ["launch_seat_scratch_unsafe"])
                self.assertEqual(self.quit_refused_rows(fixture), [], "an append through a symlink wrote a row")

    def test_a_successful_retire_writes_no_quit_refused_row(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(fixture, transcript, marker=marker)

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((watch / f"retired-{TARGET}.txt").is_file())
            self.assertEqual(self.quit_sent_rows(fixture), [TARGET])
            self.assertEqual(self.quit_refused_rows(fixture), [])

    def test_a_ledger_holding_a_quit_refused_row_passes_the_launcher_validator(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)
            fields = ["2026-09-25T12:30:00Z", "quit-refused", TARGET, "launch_seat_retire_stop_timeout", *["-"] * 9]
            with (fixture.scratch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
                stream.write("\t".join(fields) + "\n")

            result = self.run_retire(fixture, transcript, marker=marker, env_update={"CMUX_PROMPT": "1"})

            self.assertNotIn("launch_seat_retire_malformed_ledger", result.stderr)
            self.assertIn("launch_seat_retire_stop_refused", result.stderr)

    def test_a_malformed_quit_refused_row_is_a_malformed_ledger(self) -> None:
        token = "launch_seat_retire_stop_timeout"
        bad_rows = {
            "missing_token": ["-", *["-"] * 9],
            "token_not_a_refusal": ["stop_timeout", *["-"] * 9],
            "filled_extra_column": [token, *["-"] * 5, "somebody", *["-"] * 3],
            "filled_last_column": [token, *["-"] * 8, "7"],
        }
        for name, tail in bad_rows.items():
            with self.subTest(case=name):
                temp, fixture = self.fixture()
                self.addCleanup(temp.cleanup)
                process, marker = self.start_target(fixture)
                _, transcript = self.prepare_retire(fixture, process.pid)
                fields = ["2026-09-25T12:30:00Z", "quit-refused", TARGET, *tail]
                with (fixture.scratch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
                    stream.write("\t".join(fields) + "\n")

                result = self.run_retire(fixture, transcript, marker=marker)

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("launch_seat_retire_malformed_ledger", result.stderr)

    def test_accept_handoff_records_the_ack_before_it_types_quit(self) -> None:
        result, fixture, _ = self.run_accept_handoff_to_exit_timeout(None)

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        seen = (fixture.scratch / "seat-lifecycle.tsv.at-quit").read_text(encoding="utf-8")
        self.assertEqual(seen, "ack", "the ack row was not in the ledger when /quit was typed")

    def test_retire_skips_send_when_recorded_pid_is_already_gone(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            _, transcript = self.prepare_retire(fixture, 999999)

            result = self.run_retire(fixture, transcript)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.typed_calls(fixture), [])
            self.assertEqual(
                self.close_calls(fixture),
                [f"close-workspace --workspace {TARGET_WS_UUID}"],
            )
    def test_retire_already_gone_confirmation_never_forces_without_identity_proof(
        self,
    ) -> None:
        temp, fixture = self.fixture()
        with temp:
            _, transcript = self.prepare_retire(fixture, 999999)

            result = self.run_retire(
                fixture,
                transcript,
                env_update={"CMUX_CLOSE_CONFIRM": "1"},
            )

            self.assertEqual(
                self.close_calls(fixture),
                [f"close-workspace --workspace {TARGET_WS_UUID}"],
                "unproven process exit allowed a force close",
            )
            self.assertEqual(result.returncode, 3)
            self.assertIn("DENIED at retire. Run by hand: !", result.stderr)

    def test_retire_unrelated_running_process_error_never_forces(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_CLOSE_ERROR": "wrong ref while checking running process metadata"
                },
            )

            self.assertEqual(
                self.close_calls(fixture),
                [f"close-workspace --workspace {TARGET_WS_UUID}"],
                "unrelated close error triggered --force",
            )
            self.assertEqual(result.returncode, 3)
            self.assertIn(
                "wrong ref while checking running process metadata", result.stderr
            )

    def test_retire_live_seat_with_cmux_helpers_forces_once_and_receipts(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            spool = self.start_helper("hooks", "claude", "spool-forwarder")
            inbox = self.start_helper("inbox-wait")
            watch, transcript = self.prepare_retire(
                fixture, process.pid, predecessor=True
            )
            workspaces = (
                "workspace:700 DI20-earlier\n"
                f"workspace:701 {TARGET}\n"
                f"workspace:702 {SUCCESSOR}"
            )

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                workspace_list=workspaces,
                env_update={"CMUX_HELPER_PIDS": f"{spool.pid} {inbox.pid}"},
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIsNotNone(process.poll(), "target claude-like process stayed alive")
            self.assertIsNone(spool.poll(), "fake spool-forwarder exited unexpectedly")
            self.assertIsNone(inbox.poll(), "fake inbox-wait exited unexpectedly")
            self.assertEqual(
                self.close_calls(fixture),
                [
                    f"close-workspace --workspace {TARGET_WS_UUID}",
                    f"close-workspace --workspace {TARGET_WS_UUID} --force",
                ],
            )
            self.assertTrue((watch / f"retired-{TARGET}.txt").is_file())
            self.assertIn("live predecessor seats: 1\n", result.stdout)


    def test_retire_and_accept_handoff_print_nonfatal_cleanup_plan(self) -> None:
        global LAUNCH_SEAT
        original = LAUNCH_SEAT
        for command in ("retire", "accept-handoff"):
            temp, fixture = self.fixture()
            with temp:
                copied = fixture.root / "scripts"
                copied.mkdir()
                shutil.copy2(original, copied / "launch-seat.sh")
                shutil.copy2(ROOT / "scripts" / "safe-send.sh", copied / "safe-send.sh")
                shutil.copy2(ROOT / "scripts" / "cmux-calls.sh", copied / "cmux-calls.sh")
                shutil.copy2(ROOT / "scripts" / "model-selection.sh", copied / "model-selection.sh")
                shutil.copy2(ROOT / "scripts" / "model-identity.sh", copied / "model-identity.sh")
                (copied / "lib").mkdir()
                bounded_log = fixture.root / "bounded-run.log"
                (copied / "lib" / "bounded-run.py").write_text(
                    "#!/usr/bin/env python3\n"
                    "import pathlib, subprocess, sys, time\n"
                    f"log = pathlib.Path({str(bounded_log)!r})\n"
                    "log.open('a', encoding='utf-8').write(' '.join(sys.argv[1:]) + '\\n')\n"
                    "if sys.argv[1] == '--deadline-in': print(time.monotonic() + 30); raise SystemExit(0)\n"
                    "raise SystemExit(subprocess.run(sys.argv[3:]).returncode)\n",
                    encoding="utf-8",
                )
                shutil.copy2(
                    ROOT / "scripts" / "lib" / "sandbox-envelope.sh",
                    copied / "lib" / "sandbox-envelope.sh",
                )
                copied_skills = fixture.root / "scripts" / "lanes"
                copied_skills.mkdir(parents=True)
                shutil.copy2(
                    ROOT / "scripts" / "lanes" / "spawn_ledger.py",
                    copied_skills / "spawn_ledger.py",
                )
                # The modules spawn_ledger.py imports, so the copy loads as it
                # does in the tree.
                for relative in (
                    "scripts/lane_engine_identity.py",
                    "scripts/lane_engine.py",
                    "skills/_lib/overrides.py",
                    "skills/_lib/model_registry.py",
                ):
                    (fixture.root / relative).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(ROOT / relative, fixture.root / relative)
                sweep = copied / "worktree-sweep.py"
                sweep.write_text(
                    "#!/usr/bin/env python3\nprint('stub cleanup plan')\nraise SystemExit(9)\n",
                    encoding="utf-8",
                )
                sweep.chmod(0o755)
                LAUNCH_SEAT = copied / "launch-seat.sh"
                try:
                    _, transcript = self.prepare_retire(
                        fixture, 999999, ack=command == "retire"
                    )
                    result = self.run_retire(fixture, transcript, command=command)
                finally:
                    LAUNCH_SEAT = original
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("stub cleanup plan", result.stdout)
                self.assertIn("cleanup plan unavailable", result.stderr)
                self.assertIn("worktree-sweep.py plan", bounded_log.read_text(encoding="utf-8"))

    def test_retire_keeps_success_when_post_close_list_fails(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            _, transcript = self.prepare_retire(fixture, 999999)

            result = self.run_retire(
                fixture,
                transcript,
                env_update={"CMUX_LIST_FAIL_AFTER_CLOSE": "1"},
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("live predecessor seats: unknown\n", result.stdout)
            self.assertEqual(
                self.close_calls(fixture),
                [f"close-workspace --workspace {TARGET_WS_UUID}"],
            )

    def test_retire_shared_row_addresses_only_recorded_surface(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(
                fixture, process.pid, shared=True
            )

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_SURFACE_LIST_OUTPUT": "surface:71 target\nsurface:72 neighbor"
                },
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                self.typed_calls(fixture),
                [
                    f"send --surface {TARGET_SURFACE_UUID} -- /quit",
                    f"send-key --surface {TARGET_SURFACE_UUID} Enter",
                ],
            )
            self.assertEqual(
                self.close_calls(fixture),
                [f"close-surface --surface {TARGET_SURFACE_UUID}"],
            )

    def test_retire_names_subagent_that_changes_during_settle(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            _, transcript = self.prepare_retire(fixture, 999999)
            subagents = transcript.parent / self.session_id / "subagents"
            subagents.mkdir(parents=True)
            subagent = subagents / "agent-1.jsonl"
            subagent.write_text('{"type":"assistant"}\n', encoding="utf-8")
            os.utime(subagent, (1, 1))

            result = self.run_retire(
                fixture,
                transcript,
                env_update={"RETIRE_SETTLE_MUTATE": str(subagent)},
            )

            self.assertEqual(result.returncode, 2)
            self.assertIn("launch_seat_retire_live_writing", result.stderr)
            self.assertIn(str(subagent), result.stderr)
            self.assertEqual(self.close_calls(fixture), [])

    # --- Idle wait, cmux UUID identity and close gate -------------------------

    def ack_row(self, successor: str) -> str:
        return "\t".join(
            [STAMP, "ack", TARGET, "-", "-", "-", "-", "-", "-", "-", successor, "-", "-"]
        )

    def assert_nothing_typed_or_closed(self, fixture: LifecycleFixture, result) -> None:
        self.assertEqual(self.typed_calls(fixture), [], result.stderr)
        self.assertEqual(self.close_calls(fixture), [], result.stderr)

    def test_retire_waits_for_busy_target_to_go_idle_then_closes(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture, transcript, marker=marker, env_update={"CMUX_BUSY_READS": "2"}
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(fixture.sleeps().count("5"), 2, fixture.sleeps())
            # Two busy captures, one idle capture, then safe-send's re-check.
            self.assertEqual(fixture.reads(), 4)
            self.assertEqual(
                self.typed_calls(fixture),
                [
                    f"send --workspace {TARGET_WS_UUID} -- /quit",
                    f"send-key --workspace {TARGET_WS_UUID} Enter",
                ],
            )
            self.assertEqual(
                self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
            )
            self.assertTrue((watch / f"retired-{TARGET}.txt").is_file())

    def test_accept_handoff_waits_for_busy_predecessor_then_closes(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid, ack=False)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                command="accept-handoff",
                env_update={"CMUX_BUSY_READS": "1"},
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(
                result.stdout.startswith(
                    f"accepted {TARGET} by {SUCCESSOR}; retired {TARGET} watcher="
                ),
                result.stdout,
            )
            lifecycle = (fixture.scratch / "seat-lifecycle.tsv").read_text(encoding="utf-8")
            self.assertEqual(lifecycle.count("\tack\t"), 1)
            self.assertEqual(fixture.sleeps().count("5"), 1, fixture.sleeps())
            self.assertEqual(
                self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
            )

    def late_quit_registries(self, fixture: LifecycleFixture) -> tuple[Path, bytes, Path, bytes]:
        """Private cleanup registries: one predecessor row, an empty successor registry."""
        header = "repo\tpath\tkind\tseat\trow\tcreated_at\n"

        def private(directory: Path, rows: str = "") -> Path:
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o700)
            registry = directory / "cleanup-items.tsv"
            registry.write_text(header + rows, encoding="utf-8")
            registry.chmod(0o600)
            return registry

        # The row's worktree lies under the predecessor's scratch, a root transfer carries from.
        row = "\t".join(
            [
                str(fixture.root.resolve() / "repo"),
                str(fixture.scratch.resolve() / "row-wt"),
                "worktree",
                TARGET,
                "ROW",
                STAMP,
            ]
        )
        predecessor = private(fixture.canonical_watch_scratch, row + "\n")
        successor = private(fixture.scratch / f"watch-{SUCCESSOR}")
        return predecessor, predecessor.read_bytes(), successor, successor.read_bytes()

    def test_accept_handoff_transfers_cleanup_rows_when_quit_is_drawn_late(self) -> None:
        # T7: the first read after typing still shows the empty input row.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid, ack=False)
            predecessor, predecessor_before, successor, _ = self.late_quit_registries(fixture)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                command="accept-handoff",
                env_update={"CMUX_LATE_READS": "1"},
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("launch_seat_retire_stop_refused", result.stderr)
            self.assertNotIn("cleanup rows not transferred", result.stderr)
            self.assertIn(
                f"cleanup_transfer: 1 rows from {TARGET} to {SUCCESSOR}",
                result.stdout.splitlines(),
                result.stdout + result.stderr,
            )
            self.assertEqual(
                self.typed_calls(fixture),
                [
                    f"send --workspace {TARGET_WS_UUID} -- /quit",
                    f"send-key --workspace {TARGET_WS_UUID} Enter",
                ],
            )
            rows = [line.split("\t") for line in successor.read_text(encoding="utf-8").splitlines()[1:]]
            self.assertEqual([item[3] for item in rows], [SUCCESSOR])
            self.assertEqual(predecessor.read_bytes(), predecessor_before)
            self.assertEqual(
                self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
            )

    def test_accept_handoff_moves_rows_when_quit_is_never_drawn(self) -> None:
        # T8: the typed /quit never shows, so retire refuses and the
        # predecessor keeps running; the accepted handoff still moves its row.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid, ack=False)
            predecessor, predecessor_before, successor, _ = (
                self.late_quit_registries(fixture)
            )

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                command="accept-handoff",
                env_update={"CMUX_LATE_READS": "100000"},
            )

            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stop_refused", result.stderr)
            self.assertIn("safe_send_refused_input_unconfirmed: pane_input_not_visible", result.stderr)
            self.assertIn(
                f"cleanup_transfer: 1 rows from {TARGET} to {SUCCESSOR}",
                result.stdout.splitlines(),
                result.stdout + result.stderr,
            )
            self.assertIn(
                f"warning: retirement of {TARGET} did not complete in this run "
                f"(launch_seat_retire_stop_refused); cleanup rows were still offered "
                f"to {SUCCESSOR} under the recorded handoff",
                result.stderr,
            )
            self.assertEqual(
                self.typed_calls(fixture), [f"send --workspace {TARGET_WS_UUID} -- /quit"]
            )
            rows = [line.split("\t") for line in successor.read_text(encoding="utf-8").splitlines()[1:]]
            self.assertEqual([item[3] for item in rows], [SUCCESSOR])
            self.assertEqual(predecessor.read_bytes(), predecessor_before)
            self.assertEqual(self.close_calls(fixture), [])
            self.assertFalse((fixture.canonical_watch_scratch / f"retired-{TARGET}.txt").exists())
            self.assertIsNone(process.poll(), "the predecessor exited")

    def test_retire_identity_mismatch_refuses_without_waiting(self) -> None:
        # Characterization: green before the idle wait existed too.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(
                fixture, session_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            )
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                process_session_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                env_update={"CMUX_BUSY": "1"},
            )

            self.assertEqual(result.returncode, 2)
            self.assertIn("launch_seat_retire_process_identity_unproven", result.stderr)
            self.assertEqual(fixture.reads(), 0, "an unproven identity read the pane")
            self.assertNotIn("5", fixture.sleeps(), "an unproven identity waited")
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_refuses_unknown_process_state_before_typing(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture, transcript, marker=marker, env_update={"PS_UNKNOWN": "1"}
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_process_state_unknown", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)
            self.assertIsNone(process.poll())

    def test_retire_refuses_unknown_process_state_during_idle_wait(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_BUSY_READS": "1",
                    "PS_UNKNOWN_FILE": str(fixture.root / "cmux-busy-seen"),
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_process_state_unknown", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_refuses_unknown_process_state_during_exit_wait(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={"PS_UNKNOWN_FILE": str(fixture.root / "cmux-sendkey-seen")},
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_process_state_unknown", result.stderr)
            self.assertIn("a /quit may be queued in the target pane", result.stderr)
            self.assertEqual(self.close_calls(fixture), [])
            process.wait(timeout=5)
            reaped = marker.with_name("seat-reaped")
            deadline = time.monotonic() + 5
            while not reaped.is_file() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(
                reaped.is_file(),
                "target child reaper did not finish before fixture cleanup",
            )

    def test_retire_refuses_process_swapped_during_idle_wait(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_BUSY_READS": "1",
                    "PS_SWAP_FILE": str(fixture.root / "cmux-busy-seen"),
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_process_identity_unproven", result.stderr)
            self.assertEqual(fixture.sleeps().count("5"), 1, fixture.sleeps())
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_refuses_workspace_replaced_during_idle_wait(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_BUSY_READS": "1",
                    # The same ref and the same name, now on another workspace.
                    "CMUX_WORKSPACE_LIST_AFTER_BUSY": (
                        f"workspace:701 {REPLACEMENT_UUID} {TARGET}\n"
                        f"workspace:702 {SUCCESSOR}"
                    ),
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_unresolved_workspace", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_refuses_shared_surface_replaced_during_idle_wait(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid, shared=True)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_BUSY_READS": "1",
                    "CMUX_SURFACE_LIST_OUTPUT": "surface:71 target\nsurface:72 neighbor",
                    "CMUX_SURFACE_LIST_AFTER_BUSY": (
                        "surface:71 ffffffff-ffff-4fff-9fff-ffffffffffff target"
                    ),
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_unresolved_workspace", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_refuses_transcript_swapped_during_idle_wait(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_BUSY_READS": "1",
                    "CMUX_REPLACE_ON_BUSY": str(transcript),
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stale_identity", result.stderr)
            self.assertIn("the session transcript was replaced", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_refuses_ack_conflict_during_idle_wait(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)
            lifecycle = fixture.scratch / "seat-lifecycle.tsv"

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_BUSY_READS": "1",
                    "CMUX_APPEND_ON_BUSY": f"{lifecycle}\t"
                    + self.ack_row("DI20-other").replace("\t", "\\t"),
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stale_identity", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_refuses_ack_lost_during_idle_wait(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)
            lifecycle = fixture.scratch / "seat-lifecycle.tsv"

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_BUSY_READS": "1",
                    "CMUX_DROP_ON_BUSY": f"{lifecycle}\t\tack\t",
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stale_identity", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_refuses_stale_done_txt_after_transcript_growth(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_self_contained(fixture, process.pid, "CLOSE")

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_BUSY_READS": "1",
                    "CMUX_TOUCH_ON_BUSY": str(transcript),
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stale_identity", result.stderr)
            self.assertIn("newer than done.txt", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_refuses_lost_later_launch_during_idle_wait(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(fixture, process.pid, ack=False)
            done = watch / "done.txt"
            done.write_text("DONE packet final\n", encoding="utf-8")
            stamp = transcript.stat().st_mtime + 1
            os.utime(done, (stamp, stamp))
            ledger = fixture.scratch / "launch-ledger.tsv"

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_BUSY_READS": "1",
                    "CMUX_DROP_ON_BUSY": f"{ledger}\tworkspace:702",
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stale_identity", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_no_ack_done_path_waits_then_closes(self) -> None:
        # The positive twin of the test above: the same fallback path closes
        # when nothing changes during the wait.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(fixture, process.pid, ack=False)
            done = watch / "done.txt"
            done.write_text("DONE packet final\n", encoding="utf-8")
            stamp = transcript.stat().st_mtime + 1
            os.utime(done, (stamp, stamp))

            result = self.run_retire(
                fixture, transcript, marker=marker, env_update={"CMUX_BUSY_READS": "1"}
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(
                self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
            )

    def test_retire_refuses_row_without_uuid(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)
            lifecycle = fixture.scratch / "seat-lifecycle.tsv"
            lifecycle.write_text(
                lifecycle.read_text(encoding="utf-8").replace(TARGET_WS_UUID, "-"),
                encoding="utf-8",
            )

            result = self.run_retire(fixture, transcript, marker=marker)

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_target_uuid_unrecorded", result.stderr)
            self.assertIn("no close line can be named", result.stderr)
            self.assertNotIn("close-workspace --workspace workspace:", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)
            self.assertIsNone(process.poll())

    def test_retire_refuses_same_ref_same_name_replacement(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                workspace_list=(
                    f"workspace:701 {REPLACEMENT_UUID} {TARGET}\nworkspace:702 {SUCCESSOR}"
                ),
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_unresolved_workspace", result.stderr)
            self.assert_nothing_typed_or_closed(fixture, result)

    def test_retire_refuses_close_when_pid_is_live_again(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)
            reuse = fixture.root / "pid-reused"

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={"SETTLE_TOUCH": str(reuse), "PS_REUSE_FILE": str(reuse)},
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stale_identity", result.stderr)
            self.assertIn("is running again", result.stderr)
            self.assertEqual(self.close_calls(fixture), [])

    def test_retire_refuses_close_when_ref_names_another_workspace(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)
            mark = fixture.root / "settled"

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "SETTLE_TOUCH": str(mark),
                    "CMUX_LIST_MARK": str(mark),
                    "CMUX_WORKSPACE_LIST_AFTER_MARK": (
                        f"workspace:701 {REPLACEMENT_UUID} {TARGET}\n"
                        f"workspace:702 {SUCCESSOR}"
                    ),
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_unresolved_workspace", result.stderr)
            self.assertIn("do not close it by ref", result.stderr)
            self.assertEqual(self.close_calls(fixture), [])

    def test_retire_refuses_close_after_conflicting_ack(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "SETTLE_APPEND_FILE": str(fixture.scratch / "seat-lifecycle.tsv"),
                    "SETTLE_APPEND_LINE": self.ack_row("DI20-other"),
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stale_identity", result.stderr)
            self.assertEqual(self.close_calls(fixture), [])

    def test_retire_regates_before_force_retry(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                env_update={
                    "CMUX_CLOSE_CONFIRM": "1",
                    "CMUX_WORKSPACE_LIST_AFTER_PLAIN_CLOSE": (
                        f"workspace:701 {REPLACEMENT_UUID} {TARGET}\n"
                        f"workspace:702 {SUCCESSOR}"
                    ),
                },
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_unresolved_workspace", result.stderr)
            self.assertEqual(
                self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
            )

    def test_retire_send_failure_is_not_retried(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture, transcript, marker=marker, env_update={"CMUX_SEND_RC": "8"}
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stop_refused", result.stderr)
            self.assertIn("safe_send_failed_send", result.stderr)
            self.assertEqual(
                self.typed_calls(fixture), [f"send --workspace {TARGET_WS_UUID} -- /quit"]
            )
            self.assertNotIn("5", fixture.sleeps())
            self.assertEqual(self.close_calls(fixture), [])

    def test_retire_enter_failure_is_not_retried_or_closed(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_retire(fixture, process.pid)

            result = self.run_retire(
                fixture, transcript, marker=marker, env_update={"CMUX_SEND_KEY_RC": "8"}
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("launch_seat_retire_stop_refused", result.stderr)
            self.assertIn("safe_send_failed_enter", result.stderr)
            self.assertEqual(
                self.typed_calls(fixture),
                [
                    f"send --workspace {TARGET_WS_UUID} -- /quit",
                    f"send-key --workspace {TARGET_WS_UUID} Enter",
                ],
            )
            self.assertNotIn("5", fixture.sleeps())
            self.assertEqual(self.close_calls(fixture), [])

    def run_safe_send(
        self, fixture: LifecycleFixture, target: str, env_update: dict[str, str]
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(
            {
                "CMUX_LOG": str(fixture.cmux_log),
                "CMUX_STATE": str(fixture.root / "cmux-state"),
                "CMUX_CLOSED_STATE": str(fixture.root / "cmux-closed"),
                "CMUX_ROOT": str(fixture.root),
            }
        )
        env.update(env_update)
        return subprocess.run(
            [
                str(ROOT / "scripts" / "safe-send.sh"),
                "--cmux",
                str(fixture.bin / "cmux"),
                "--require-idle",
                target,
                "/quit",
            ],
            env=env,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )

    def test_safe_send_maps_transport_failures_to_dedicated_exits(self) -> None:
        for update, status, message in (
            ({"CMUX_SEND_RC": "8"}, 10, "safe_send_failed_send"),
            ({"CMUX_SEND_KEY_RC": "8"}, 11, "safe_send_failed_enter"),
        ):
            with self.subTest(update=update):
                temp, fixture = self.fixture()
                with temp:
                    result = self.run_safe_send(fixture, "workspace:701", update)

                    self.assertEqual(result.returncode, status, result.stderr)
                    self.assertIn(message, result.stderr)

    def test_safe_send_addresses_uuid_targets_by_bare_uuid(self) -> None:
        for target, expected in (
            (f"workspace-id:{TARGET_WS_UUID}", f"send --workspace {TARGET_WS_UUID} -- /quit"),
            (f"surface-id:{TARGET_SURFACE_UUID}", f"send --surface {TARGET_SURFACE_UUID} -- /quit"),
        ):
            with self.subTest(target=target):
                temp, fixture = self.fixture()
                with temp:
                    result = self.run_safe_send(fixture, target, {})

                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(expected, fixture.cmux_calls())
        for target in ("workspace-id:not-a-uuid", f"window-id:{TARGET_WS_UUID}"):
            with self.subTest(target=target):
                temp, fixture = self.fixture()
                with temp:
                    result = self.run_safe_send(fixture, target, {})

                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("safe_send_refused_target", result.stderr)
                    self.assertEqual(fixture.cmux_calls(), [])

    def test_retire_bounded_steps_end_at_their_deadline(self) -> None:
        # Slow (about 40 seconds): each case hangs one bounded step, so it can
        # only end at that phase's real deadline. The cases run concurrently.
        cases = {
            "read-screen hang": ({"CMUX_READ_HANG": "1"}, "launch_seat_retire_idle_wait_timeout"),
            "poll list hang": (
                {"CMUX_BUSY_READS": "1", "CMUX_LIST_HANG_AFTER_BUSY": "1"},
                "launch_seat_retire_idle_wait_timeout",
            ),
            "evidence FIFO hang": ({"CMUX_BUSY_READS": "1"}, "launch_seat_retire_idle_wait_timeout"),
            "sleep hang": (
                {"CMUX_BUSY_READS": "1", "SLEEP_HANG": "1"},
                "launch_seat_retire_idle_wait_timeout",
            ),
            "close gate hang": (
                {"CMUX_LIST_HANG_AFTER_SENDKEY": "1"},
                "launch_seat_retire_gate_timeout",
            ),
        }
        prepared = {}
        for name, (update, _) in cases.items():
            temp, fixture = self.fixture()
            process, marker = self.start_target(fixture)
            # `temp.cleanup` stops the target and joins its reap thread before it
            # removes the directory, whatever order the cleanups run in.
            self.addCleanup(temp.cleanup)
            _, transcript = self.prepare_retire(fixture, process.pid)
            update = dict(update)
            if name == "evidence FIFO hang":
                update["CMUX_FIFO_ON_BUSY"] = str(fixture.scratch / "launch-ledger.tsv")
            prepared[name] = (fixture, transcript, marker, update)
        results: dict[str, tuple[subprocess.CompletedProcess[str] | None, float]] = {}

        def run(name: str) -> None:
            fixture, transcript, marker, update = prepared[name]
            began = time.monotonic()
            try:
                result = self.run_retire(
                    fixture, transcript, marker=marker, env_update=update, timeout=90
                )
            except subprocess.TimeoutExpired:
                result = None
            results[name] = (result, time.monotonic() - began)

        threads = [threading.Thread(target=run, args=(name,)) for name in cases]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        for name, (_, reason) in cases.items():
            with self.subTest(case=name):
                fixture = prepared[name][0]
                result, elapsed = results[name]
                self.assertIsNotNone(
                    result, f"{name}: retire was still running after 90s; the step is unbounded"
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertIn("DENIED at retire. Run by hand: !", result.stderr)
                self.assertLess(elapsed, 70)
                self.assertEqual(self.close_calls(fixture), [])
                if name != "close gate hang":
                    self.assertEqual(self.typed_calls(fixture), [])

    # --- retire --no-successor: a lane that ends with no successor -----------

    NO_SUCCESSOR = ("--no-successor",)
    INAPPLICABLE = "launch_seat_retire_no_successor_inapplicable"

    def assert_no_successor_refused(
        self,
        fixture: LifecycleFixture,
        process: subprocess.Popen[str],
        result: subprocess.CompletedProcess[str],
        token: str,
        detail: str | None = None,
    ) -> None:
        """Refused by exactly `token`: nothing typed, nothing closed, target alive."""
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self.refusal_tokens(result.stderr), [token], result.stderr)
        if detail is not None:
            self.assertIn(detail, result.stderr)
        self.assert_nothing_typed_or_closed(fixture, result)
        self.assertIsNone(process.poll(), "refusal stopped the target")
        self.assertEqual(self.quit_sent_rows(fixture), [])

    def assert_no_successor_retired(
        self,
        fixture: LifecycleFixture,
        process: subprocess.Popen[str],
        watch: Path,
        result: subprocess.CompletedProcess[str],
    ) -> None:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNotNone(process.poll(), "retire closed before exit")
        self.assertEqual(
            self.typed_calls(fixture),
            [
                f"send --workspace {TARGET_WS_UUID} -- /quit",
                f"send-key --workspace {TARGET_WS_UUID} Enter",
            ],
        )
        self.assertEqual(
            self.close_calls(fixture), [f"close-workspace --workspace {TARGET_WS_UUID}"]
        )
        self.assertTrue((watch / f"retired-{TARGET}.txt").is_file())
        self.assertEqual(self.quit_sent_rows(fixture), [TARGET])

    def test_no_successor_retires_a_roll_lane_on_its_done_txt(self) -> None:
        # Ledger rows exactly as a lane launched before the flag existed has
        # them: column 12 `-`, or a numeric WRAP override. Without the flag the
        # same fixture refuses missing_successor
        # (test_roll_target_with_done_txt_still_needs_a_successor).
        for column12 in ("-", "200000"):
            with self.subTest(column12=column12):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    watch, transcript = self.prepare_design(
                        fixture, process.pid, done="DONE lane final\n", column12=column12
                    )

                    result = self.run_retire(
                        fixture,
                        transcript,
                        marker=marker,
                        workspace_list=f"workspace:701 {TARGET}",
                        extra_args=self.NO_SUCCESSOR,
                    )

                    self.assert_no_successor_retired(fixture, process, watch, result)

    def test_no_successor_retires_a_continuation_lane_on_its_done_txt(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_self_contained(fixture, process.pid, "continuation")

            result = self.run_retire(
                fixture,
                transcript,
                marker=marker,
                workspace_list=f"workspace:701 {TARGET}",
                extra_args=self.NO_SUCCESSOR,
            )

            self.assert_no_successor_retired(fixture, process, watch, result)

    def test_no_successor_with_a_recorded_acknowledgement_is_inapplicable(self) -> None:
        # The ack names a successor that is present and valid, so the flagless
        # retire would succeed; the flag is refused, never silently ignored.
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(fixture, process.pid)
            self.write_fresh_done(watch, transcript)

            result = self.run_retire(
                fixture, transcript, marker=marker, extra_args=self.NO_SUCCESSOR
            )

            self.assert_no_successor_refused(
                fixture, process, result, self.INAPPLICABLE,
                "an acknowledgement is already recorded for",
            )
            self.assertIn("rerun without --no-successor", result.stderr)

    def test_no_successor_with_a_later_launch_row_is_inapplicable(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_retire(fixture, process.pid, ack=False)
            self.write_fresh_done(watch, transcript)

            result = self.run_retire(
                fixture, transcript, marker=marker, extra_args=self.NO_SUCCESSOR
            )

            self.assert_no_successor_refused(
                fixture, process, result, self.INAPPLICABLE,
                "a later launch row is already recorded after",
            )
            self.assertIn("rerun without --no-successor", result.stderr)

    def test_no_successor_on_an_ineligible_kind_is_inapplicable(self) -> None:
        for kind, column12 in (("CLOSE", "-"), ("ROLL", "design"), ("MERGE", "-")):
            with self.subTest(kind=kind, column12=column12):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    if kind == "ROLL":
                        _, transcript = self.prepare_design(fixture, process.pid)
                    else:
                        _, transcript = self.prepare_self_contained(fixture, process.pid, kind)

                    result = self.run_retire(
                        fixture,
                        transcript,
                        marker=marker,
                        workspace_list=f"workspace:701 {TARGET}",
                        extra_args=self.NO_SUCCESSOR,
                    )

                    self.assert_no_successor_refused(
                        fixture, process, result, self.INAPPLICABLE,
                        "applies only to a ROLL or continuation lane",
                    )
                    self.assertIn(f"launched as kind {kind}", result.stderr)
                    self.assertIn("rerun without --no-successor", result.stderr)

    def test_no_successor_without_done_txt_refuses_no_ack(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_self_contained(fixture, process.pid, "ROLL", done=None)

            result = self.run_retire(
                fixture, transcript, marker=marker, extra_args=self.NO_SUCCESSOR
            )

            self.assert_no_successor_refused(
                fixture, process, result, "launch_seat_retire_no_ack"
            )

    def test_no_successor_with_done_txt_only_in_the_launch_scratch_refuses_no_ack(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            watch, transcript = self.prepare_self_contained(fixture, process.pid, "ROLL", done=None)
            planted = fixture.scratch / "done.txt"
            planted.write_text("DONE planted\n", encoding="utf-8")
            stamp = transcript.stat().st_mtime + 1
            os.utime(planted, (stamp, stamp))

            result = self.run_retire(
                fixture, transcript, marker=marker, extra_args=self.NO_SUCCESSOR
            )

            self.assert_no_successor_refused(
                fixture, process, result, "launch_seat_retire_no_ack"
            )
            self.assertFalse((watch / "done.txt").exists())

    def test_no_successor_with_a_stale_done_txt_refuses_stale_identity(self) -> None:
        temp, fixture = self.fixture()
        with temp:
            process, marker = self.start_target(fixture)
            _, transcript = self.prepare_self_contained(
                fixture, process.pid, "ROLL", done_age=100
            )

            result = self.run_retire(
                fixture, transcript, marker=marker, extra_args=self.NO_SUCCESSOR
            )

            self.assert_no_successor_refused(
                fixture, process, result, "launch_seat_retire_stale_identity"
            )

    def test_no_successor_refuses_evidence_that_appears_during_the_idle_wait(self) -> None:
        later_launch = "\\t".join(
            [
                STAMP, "ROLL", "claude", "claude-opus-5", "high", "/tmp/DI20-worktree",
                "/tmp/DI20-brief", "workspace:702", "7002", "launched", "-", "-",
            ]
        )
        cases = {
            "later launch": lambda fixture: (
                f"{fixture.scratch / 'launch-ledger.tsv'}\t{later_launch}"
            ),
            "ack": lambda fixture: (
                f"{fixture.scratch / 'seat-lifecycle.tsv'}\t"
                + self.ack_row(SUCCESSOR).replace("\t", "\\t")
            ),
        }
        for name, append in cases.items():
            with self.subTest(appended=name):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    _, transcript = self.prepare_self_contained(fixture, process.pid, "ROLL")

                    result = self.run_retire(
                        fixture,
                        transcript,
                        marker=marker,
                        env_update={
                            "CMUX_BUSY_READS": "1",
                            "CMUX_APPEND_ON_BUSY": append(fixture),
                        },
                        extra_args=self.NO_SUCCESSOR,
                    )

                    self.assert_no_successor_refused(
                        fixture, process, result, "launch_seat_retire_stale_identity",
                        "evidence changed",
                    )

    def test_no_successor_is_unknown_to_acknowledge_and_accept_handoff(self) -> None:
        for command in ("acknowledge", "accept-handoff"):
            with self.subTest(command=command):
                temp, fixture = self.fixture()
                with temp:
                    process, marker = self.start_target(fixture)
                    watch, transcript = self.prepare_retire(fixture, process.pid, ack=False)
                    self.write_fresh_done(watch, transcript)
                    lifecycle = fixture.scratch / "seat-lifecycle.tsv"
                    before = lifecycle.read_text(encoding="utf-8")

                    result = self.run_retire(
                        fixture,
                        transcript,
                        marker=marker,
                        command=command,
                        extra_args=self.NO_SUCCESSOR,
                    )

                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("launch_seat_argument_unknown", result.stderr)
                    self.assert_nothing_typed_or_closed(fixture, result)
                    self.assertIsNone(process.poll(), "refusal stopped the target")
                    self.assertEqual(lifecycle.read_text(encoding="utf-8"), before)


class StallGuardedRunTests(unittest.TestCase):
    """`run_until_exit_or_stall` bounds the time since a run's last step, not
    the run's length. Every test of the helper drives it on an injected clock
    (one tick per poll, or frozen), so the verdict does not depend on how fast
    the host runs."""

    # A child whose backgrounded grandchild inherits its stdout/stderr pipes.
    # The grandchild naps, then creates its done file; the child publishes the
    # grandchild's pid (by a rename, so it is never read half written) and
    # waits for it. Every path reaches the script as a quoted positional
    # argument, never spliced into its text.
    PIPE_HOLDER_SCRIPT = '"$2" -c "$3" "$4" "$5" & echo "$!" > "$1.tmp"; mv "$1.tmp" "$1"; wait'
    PIPE_HOLDER_CODE = (
        "import sys, time; time.sleep(float(sys.argv[2])); open(sys.argv[1], 'w').close()"
    )

    def test_a_run_that_keeps_stepping_is_not_cut_off_however_long_it_takes(self) -> None:
        # /bin/sleep 0.5 outlasts dozens of 10 ms polls, so a bound on the whole
        # run (stall=3 ticks) would kill it; each poll sees a new step.
        steps = itertools.count()
        result = run_until_exit_or_stall(
            ["/bin/sleep", "0.5"],
            progress=lambda: next(steps),
            stall=3,
            poll=0.01,
            clock=itertools.count().__next__,
        )

        self.assertEqual(result.returncode, 0)

    def test_a_run_that_stops_stepping_is_killed_and_names_its_last_step(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired) as raised:
            run_until_exit_or_stall(
                ["/bin/sleep", "30"],
                progress=lambda: ("cmux.log:12",),
                stall=3,
                poll=0.01,
                clock=itertools.count().__next__,
            )

        self.assertIn("last observed: ('cmux.log:12',)", raised.exception.output)

    def test_a_stall_is_measured_from_the_last_step_not_from_the_start(self) -> None:
        # Progress changes on every other poll, so no gap reaches stall=3 ticks;
        # a timer that is never restarted at a step would measure from the start
        # of the run and kill this one.
        steps = itertools.count()
        result = run_until_exit_or_stall(
            ["/bin/sleep", "0.5"],
            progress=lambda: next(steps) // 2,
            stall=3,
            poll=0.01,
            clock=itertools.count().__next__,
        )

        self.assertEqual(result.returncode, 0)

    def test_a_run_that_never_stops_stepping_is_ended_at_the_ceiling(self) -> None:
        # Every poll sees a new step, so the stall bound never trips; the
        # absolute ceiling (5 ticks) must end the run, naming its last step.
        steps = itertools.count()
        with self.assertRaises(subprocess.TimeoutExpired) as raised:
            run_until_exit_or_stall(
                ["/bin/sleep", "2"],
                progress=lambda: next(steps),
                stall=3,
                poll=0.01,
                clock=itertools.count().__next__,
                ceiling=5,
            )

        self.assertIn("ceiling; last observed:", raised.exception.output)

    @classmethod
    def pipe_holder(cls, tmp: str, nap: float = 15) -> tuple[list[str], Path, Path]:
        """argv for the pipe-holding child, its grandchild-pid file and the
        grandchild's done file, both in a directory whose name has a space."""
        where = Path(tmp) / "with space"
        where.mkdir()
        pid_file, done_file = where / "grandchild.pid", where / "grandchild.done"
        argv = [
            "/bin/bash",
            "-c",
            cls.PIPE_HOLDER_SCRIPT,
            "bash",
            str(pid_file),
            sys.executable,
            cls.PIPE_HOLDER_CODE,
            str(done_file),
            str(nap),
        ]
        return argv, pid_file, done_file

    @staticmethod
    def end_grandchild(pid_file: Path, done_file: Path) -> None:
        # Only a grandchild that was published and has not finished its nap is
        # still running; a red run may have neither.
        if pid_file.exists() and not done_file.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid_file.read_text()), signal.SIGKILL)

    def test_the_pipe_holding_fixture_reaches_paths_with_spaces(self) -> None:
        # Run to its end with no nap, the fixture the kill tests rely on
        # publishes the grandchild's pid and the grandchild creates its done
        # file, both under a directory whose name has a space.
        with tempfile.TemporaryDirectory() as tmp:
            argv, pid_file, done_file = self.pipe_holder(tmp, nap=0)
            result = subprocess.run(argv, capture_output=True, text=True, timeout=60)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(pid_file.exists(), f"no grandchild pid was published: {result.stderr!r}")
            self.assertTrue(done_file.exists(), f"the grandchild wrote no done file: {result.stderr!r}")

    def test_the_stall_kill_waits_for_the_child_not_for_a_grandchild_holding_the_pipes(self) -> None:
        # After the stall kill the helper must return while the grandchild
        # still holds the pipes, before its 15 s nap ends and its done file
        # appears. Waiting for the pipes to close, or for a child that was
        # never killed, returns only after the done file is written.
        with tempfile.TemporaryDirectory() as tmp:
            argv, pid_file, done_file = self.pipe_holder(tmp)
            ticks = itertools.count().__next__

            def clock() -> float:
                # Count ticks only once the grandchild exists, so the kill
                # cannot land before there is a pipe holder to outlive it.
                return ticks() if pid_file.exists() else 0

            try:
                with self.assertRaises(subprocess.TimeoutExpired) as raised:
                    run_until_exit_or_stall(
                        argv,
                        progress=lambda: (pid_file.exists(),),
                        stall=3,
                        poll=0.01,
                        clock=clock,
                    )
                self.assertIn("no step for 3s", raised.exception.output)
                self.assertFalse(
                    done_file.exists(),
                    "the stall kill returned only after the grandchild holding the pipes ended",
                )
            finally:
                self.end_grandchild(pid_file, done_file)

    def test_the_ceiling_kill_waits_for_the_child_not_for_a_grandchild_holding_the_pipes(self) -> None:
        # The same, for the kill at the ceiling: every poll sees a new step, so
        # only the ceiling (5 ticks after the grandchild exists) ends the run.
        with tempfile.TemporaryDirectory() as tmp:
            argv, pid_file, done_file = self.pipe_holder(tmp)
            ticks = itertools.count().__next__
            steps = itertools.count()

            def clock() -> float:
                return ticks() if pid_file.exists() else 0

            try:
                with self.assertRaises(subprocess.TimeoutExpired) as raised:
                    run_until_exit_or_stall(
                        argv,
                        progress=lambda: next(steps),
                        stall=3,
                        poll=0.01,
                        clock=clock,
                        ceiling=5,
                    )
                self.assertIn("ceiling; last observed:", raised.exception.output)
                self.assertFalse(
                    done_file.exists(),
                    "the ceiling kill returned only after the grandchild holding the pipes ended",
                )
            finally:
                self.end_grandchild(pid_file, done_file)

    def test_an_error_while_watching_kills_the_child_before_it_propagates(self) -> None:
        # `progress()` fails once the grandchild exists. The helper must kill
        # the child and re-raise; without the kill, leaving the `with Popen`
        # block waits for the child, which waits out the grandchild's nap and
        # so returns only after the done file is written. The clock is frozen,
        # so neither the stall nor the ceiling can end the run first.
        with tempfile.TemporaryDirectory() as tmp:
            argv, pid_file, done_file = self.pipe_holder(tmp)

            def progress() -> tuple[()]:
                if pid_file.exists():
                    raise OSError("progress probe failed")
                return ()

            try:
                with self.assertRaisesRegex(OSError, "progress probe failed"):
                    run_until_exit_or_stall(
                        argv, progress=progress, stall=3, poll=0.01, clock=lambda: 0
                    )
                self.assertFalse(
                    done_file.exists(), "the error left the helper only after the child ended on its own"
                )
            finally:
                self.end_grandchild(pid_file, done_file)

    def test_each_kill_branch_waits_for_the_child_before_the_error_path_runs(self) -> None:
        # Leaving `with Popen` waits for the child too, so the helper's own
        # `wait()` after the stall kill and after the ceiling kill changes no
        # result a caller can see: a build without it passes every test above.
        # What it fixes is the order, the child reaped before the
        # `except BaseException` kill runs. Spy on the child and pin that order:
        # the call after a branch's first `kill()` is `wait()`, not a second
        # `kill()`. (LIFECYCLE-GUARD-HARDENS1, the ceiling branch's wait.)
        calls: list[str] = []

        class SpyPopen(subprocess.Popen):
            def kill(self) -> None:
                calls.append("kill")
                super().kill()

            def wait(self, *args: object, **kwargs: object) -> int:
                calls.append("wait")
                return super().wait(*args, **kwargs)

        steps = itertools.count()
        branches = {
            "stall": dict(progress=lambda: "same", ceiling=600),
            "ceiling": dict(progress=lambda: next(steps), ceiling=5),
        }
        for branch, options in branches.items():
            with self.subTest(branch=branch), mock.patch.object(subprocess, "Popen", SpyPopen):
                calls.clear()
                with self.assertRaises(subprocess.TimeoutExpired):
                    run_until_exit_or_stall(
                        ["/bin/sleep", "30"],
                        stall=3,
                        poll=0.01,
                        clock=itertools.count().__next__,
                        **options,
                    )
                self.assertEqual(calls[:2], ["kill", "wait"], calls)


class BoundedRunTests(unittest.TestCase):
    RUNNER = ROOT / "scripts" / "lib" / "bounded-run.py"

    def deadline_in(self, seconds: float) -> str:
        return subprocess.run(
            ["python3", str(self.RUNNER), "--deadline-in", str(seconds)],
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

    def test_kills_the_whole_process_group_at_the_deadline(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bounded-run-") as temp:
            pid_file = Path(temp) / "grandchild.pid"
            began = time.monotonic()
            result = subprocess.run(
                [
                    "python3",
                    str(self.RUNNER),
                    self.deadline_in(0.5),
                    "--",
                    "/bin/sh",
                    "-c",
                    f'/bin/sleep 30 & echo $! > "{pid_file}"; wait',
                ],
                capture_output=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 124)
            self.assertLess(time.monotonic() - began, 5)
            grandchild = int(pid_file.read_text(encoding="utf-8"))
            for _ in range(50):
                try:
                    os.kill(grandchild, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                self.fail("the grandchild survived the deadline")

    def test_passes_the_child_status_through(self) -> None:
        result = subprocess.run(
            ["python3", str(self.RUNNER), self.deadline_in(10), "--", "/bin/sh", "-c", "exit 7"],
            capture_output=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 7)

    def test_a_passed_deadline_never_starts_the_child(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bounded-run-") as temp:
            marker = Path(temp) / "started"
            result = subprocess.run(
                ["python3", str(self.RUNNER), "0", "--", "/usr/bin/touch", str(marker)],
                capture_output=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 124)
            self.assertFalse(marker.exists())

    def test_remaining_reports_whole_seconds_or_124(self) -> None:
        ahead = subprocess.run(
            ["python3", str(self.RUNNER), "--remaining", self.deadline_in(4.2)],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual((ahead.returncode, ahead.stdout.strip()), (0, "5"))
        passed = subprocess.run(
            ["python3", str(self.RUNNER), "--remaining", "0"],
            capture_output=True,
            check=False,
        )
        self.assertEqual(passed.returncode, 124)

    # The cases below pin the group-kill contract in bounded-run.py's
    # docstring. Each names the production change that turns it red.

    UNPROVEN = "bounded-run: kill unproven"

    def unproven_lines(self, text: str) -> list[str]:
        return [line for line in text.splitlines() if line.startswith(self.UNPROVEN)]

    def load_runner(self):
        spec = importlib.util.spec_from_file_location("bounded_run_under_test", self.RUNNER)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @contextlib.contextmanager
    def in_process_runner(
        self, after_spawn: Callable[[object, subprocess.Popen], None] | None = None
    ):
        """The runner module loaded by path and run inside this process.

        Its re-raise of a stop signal is replaced by a recorder (the runner
        would otherwise kill this test process). Afterwards the stop-signal
        handlers are restored, and every command group it started is killed
        and its leader reaped.
        """
        module = self.load_runner()
        saved = {signum: signal.getsignal(signum) for signum in module.STOP_SIGNALS}
        real_popen = subprocess.Popen
        real_killpg = os.killpg
        children: list[subprocess.Popen] = []
        died: list[int] = []

        def spawn(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            children.append(child)
            if after_spawn is not None:
                after_spawn(module, child)
            return child

        def record_death(signum: int) -> int:
            died.append(signum)
            return -signum

        try:
            with mock.patch.object(module.subprocess, "Popen", spawn), mock.patch.object(
                module, "die_by_signal", record_death
            ):
                yield module, children, died
        finally:
            for signum, handler in saved.items():
                signal.signal(signum, handler)
            for child in children:
                with contextlib.suppress(OSError):
                    real_killpg(child.pid, signal.SIGKILL)
                with contextlib.suppress(ChildProcessError):
                    os.waitpid(child.pid, 0)
                if child.returncode is None:
                    child.returncode = -signal.SIGKILL

    def wait_for_pid_file(self, path: Path, seconds: float = 10) -> int:
        stop = time.monotonic() + seconds
        while time.monotonic() < stop:
            with contextlib.suppress(OSError, ValueError):
                return int(path.read_text(encoding="utf-8"))
            time.sleep(0.02)
        self.fail(f"{path.name} was never written")

    def assert_group_gone(self, pgid: int, seconds: float = 2) -> None:
        stop = time.monotonic() + seconds
        while True:
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                pass
            if time.monotonic() >= stop:
                self.fail(f"process group {pgid} is still present")
            time.sleep(0.02)

    def assert_pid_gone(self, pid: int, seconds: float = 2) -> None:
        stop = time.monotonic() + seconds
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            if time.monotonic() >= stop:
                self.fail(f"pid {pid} is still present")
            time.sleep(0.02)

    def kill_group_quietly(self, pgid: int | None) -> None:
        if pgid is not None:
            with contextlib.suppress(OSError):
                os.killpg(pgid, signal.SIGKILL)

    def test_b1_deadline_kills_leader_and_same_group_member_and_proves_it(self) -> None:
        # Mutation: kill the leader pid only (os.kill for os.killpg in
        # send_kill): the member survives, the group is never proven empty, 125.
        # stderr goes to a file, not a pipe: a surviving member would hold a
        # pipe open past the runner's return.
        with tempfile.TemporaryDirectory(prefix="bounded-run-") as temp:
            leader_file = Path(temp) / "leader.pid"
            member_file = Path(temp) / "member.pid"
            stderr_file = Path(temp) / "stderr"
            leader = None
            try:
                with stderr_file.open("w", encoding="utf-8") as stderr_sink:
                    result = subprocess.run(
                        [
                            "python3",
                            str(self.RUNNER),
                            self.deadline_in(0.5),
                            "--",
                            "/bin/sh",
                            "-c",
                            f'echo $$ > "{leader_file}"; /bin/sleep 30 & echo $! > "{member_file}"; wait',
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=stderr_sink,
                        timeout=15,
                        check=False,
                    )
                stderr = stderr_file.read_text(encoding="utf-8")
                leader = int(leader_file.read_text(encoding="utf-8"))
                member = int(member_file.read_text(encoding="utf-8"))
                self.assertEqual(result.returncode, 124, stderr)
                self.assertEqual(self.unproven_lines(stderr), [])
                self.assert_group_gone(leader, seconds=0)
                self.assert_pid_gone(member)
            finally:
                self.kill_group_quietly(leader)

    def test_b2_refused_group_kill_never_trusts_the_reaped_leader(self) -> None:
        # Round-5 probe 1. killpg(SIGKILL) is refused, the leader is killed
        # and reaped, a same-group sleep lives on. Mutation: accept the
        # leader's reaped state as proof in terminate_group: exit 124.
        real_killpg = os.killpg
        refused = PermissionError(errno.EPERM, os.strerror(errno.EPERM))

        def refuse_group_kill(pgid: int, signum: int) -> None:
            if signum == signal.SIGKILL:
                raise refused
            real_killpg(pgid, signum)

        with tempfile.TemporaryDirectory(prefix="bounded-run-") as temp, self.in_process_runner() as (
            module,
            children,
            died,
        ):
            member_file = Path(temp) / "member.pid"
            stderr = io.StringIO()
            began = time.monotonic()
            with mock.patch.object(os, "killpg", refuse_group_kill), contextlib.redirect_stderr(stderr):
                status = module.main(
                    [
                        f"{time.monotonic() + 0.5:.3f}",
                        "--",
                        "/bin/sh",
                        "-c",
                        f'/bin/sleep 30 & echo $! > "{member_file}"; wait',
                    ]
                )
            elapsed = time.monotonic() - began
            self.assertEqual(status, 125)
            self.assertEqual(len(self.unproven_lines(stderr.getvalue())), 1, stderr.getvalue())
            self.assertEqual(died, [])
            self.assertLess(elapsed, 0.5 + module.GRACE_SECONDS + 2)
            # The scenario held: the leader is reaped and the member lives.
            with self.assertRaises(ChildProcessError):
                os.waitpid(children[0].pid, os.WNOHANG)
            os.kill(int(member_file.read_text(encoding="utf-8")), 0)

    def test_b3_stop_signal_during_spawn_with_refused_kill_never_resumes_waiting(self) -> None:
        # Round-5 probe 2. SIGTERM is recorded while Popen runs; every kill is
        # refused and the command lives. Mutation: on the stop path, swallow the
        # unproven result and continue the wait loop: the runner sits until the
        # deadline and returns 125 without dying by the signal.
        real_killpg = os.killpg
        real_kill = os.kill
        refused = PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        leader: list[int] = []

        def refuse_group_kill(pgid: int, signum: int) -> None:
            if signum == signal.SIGKILL:
                raise refused
            real_killpg(pgid, signum)

        def refuse_leader_kill(pid: int, signum: int) -> None:
            if leader and pid == leader[0] and signum == signal.SIGKILL:
                raise refused
            real_kill(pid, signum)

        def signal_during_spawn(module, child: subprocess.Popen) -> None:
            leader.append(child.pid)
            module.record_stop_signal(signal.SIGTERM, None)

        with self.in_process_runner(after_spawn=signal_during_spawn) as (module, children, died):
            stderr = io.StringIO()
            began = time.monotonic()
            with mock.patch.object(os, "killpg", refuse_group_kill), mock.patch.object(
                os, "kill", refuse_leader_kill
            ), contextlib.redirect_stderr(stderr):
                status = module.main([f"{time.monotonic() + 8:.3f}", "--", "/bin/sleep", "30"])
            elapsed = time.monotonic() - began
            self.assertEqual(died, [signal.SIGTERM])
            self.assertEqual(status, -signal.SIGTERM)
            self.assertEqual(len(self.unproven_lines(stderr.getvalue())), 1, stderr.getvalue())
            self.assertLess(elapsed, module.GRACE_SECONDS + 2)
            # The scenario held: the command is still running.
            os.kill(children[0].pid, 0)

    def test_b4_zombie_only_group_is_proven_after_the_leader_is_reaped(self) -> None:
        # At the deadline the command (the group's only member) is killed and
        # its reap is held back for ten polls, so the group holds only the
        # unreaped leader: killpg(pgid, 0) answers EPERM on macOS and success on
        # Linux. Mutation: treat EPERM from the probe as proof before the leader
        # is reaped: the runner returns with the leader still a zombie.
        real_killpg = os.killpg
        real_waitpid = os.waitpid
        killed: list[int] = []
        held = [10]
        probes: list[str] = []

        def note_kill(pgid: int, signum: int) -> None:
            if signum == signal.SIGKILL:
                killed.append(pgid)
            try:
                real_killpg(pgid, signum)
            except PermissionError:
                if signum == 0:
                    probes.append("EPERM")
                raise
            if signum == 0:
                probes.append("ok")

        def slow_reap(pid: int, options: int):
            if killed and options == os.WNOHANG and held[0] > 0:
                held[0] -= 1
                return 0, 0
            return real_waitpid(pid, options)

        with self.in_process_runner() as (module, children, died):
            stderr = io.StringIO()
            with mock.patch.object(os, "killpg", note_kill), mock.patch.object(
                os, "waitpid", slow_reap
            ), contextlib.redirect_stderr(stderr):
                status = module.main([f"{time.monotonic() + 0.3:.3f}", "--", "/bin/sleep", "30"])
            # The leader was reaped before the runner returned: no zombie left.
            with self.assertRaises(ChildProcessError):
                os.waitpid(children[0].pid, os.WNOHANG)
            self.assertEqual(status, 124, stderr.getvalue())
            self.assertEqual(self.unproven_lines(stderr.getvalue()), [])
            self.assertEqual(held[0], 0)
            with self.assertRaises(ProcessLookupError):
                os.killpg(children[0].pid, 0)
            if sys.platform == "darwin":
                self.assertIn("EPERM", probes)

    def test_b5_refused_kill_of_a_live_leader_returns_125_by_deadline_plus_grace(self) -> None:
        # Every kill is refused and the command lives. Mutation: a blocking
        # wait in terminate_group's reap step: the runner sits until the
        # command exits on its own and then returns 124.
        real_killpg = os.killpg
        real_kill = os.kill
        refused = PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        leader: list[int] = []

        def refuse_group_kill(pgid: int, signum: int) -> None:
            if signum == signal.SIGKILL:
                raise refused
            real_killpg(pgid, signum)

        def refuse_leader_kill(pid: int, signum: int) -> None:
            if leader and pid == leader[0] and signum == signal.SIGKILL:
                raise refused
            real_kill(pid, signum)

        def note_leader(module, child: subprocess.Popen) -> None:
            leader.append(child.pid)

        with self.in_process_runner(after_spawn=note_leader) as (module, children, died):
            stderr = io.StringIO()
            began = time.monotonic()
            with mock.patch.object(os, "killpg", refuse_group_kill), mock.patch.object(
                os, "kill", refuse_leader_kill
            ), contextlib.redirect_stderr(stderr):
                status = module.main([f"{time.monotonic() + 0.3:.3f}", "--", "/bin/sleep", "6"])
            elapsed = time.monotonic() - began
            self.assertEqual(status, 125)
            self.assertEqual(len(self.unproven_lines(stderr.getvalue())), 1, stderr.getvalue())
            self.assertLess(elapsed, 0.3 + module.GRACE_SECONDS + 2)
            os.kill(children[0].pid, 0)

    def test_b9_a_stop_signal_during_deadline_cleanup_is_not_swallowed(self) -> None:
        # SIGTERM is recorded by the first group kill on the deadline path.
        # Mutation: drop the stop-signal recheck after deadline cleanup in
        # run(): the runner returns 125 (or 124) and never dies by the signal.
        real_killpg = os.killpg
        real_kill = os.kill
        refused = PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        for refuse in (True, False):
            with self.subTest(kill_refused=refuse):
                leader: list[int] = []

                def note_leader(module, child: subprocess.Popen) -> None:
                    leader.append(child.pid)

                with self.in_process_runner(after_spawn=note_leader) as (module, children, died):

                    def signal_during_kill(pgid: int, signum: int) -> None:
                        if signum == signal.SIGKILL:
                            module.record_stop_signal(signal.SIGTERM, None)
                            if refuse:
                                raise refused
                        real_killpg(pgid, signum)

                    def refuse_leader_kill(pid: int, signum: int) -> None:
                        if refuse and leader and pid == leader[0] and signum == signal.SIGKILL:
                            raise refused
                        real_kill(pid, signum)

                    stderr = io.StringIO()
                    began = time.monotonic()
                    with mock.patch.object(os, "killpg", signal_during_kill), mock.patch.object(
                        os, "kill", refuse_leader_kill
                    ), contextlib.redirect_stderr(stderr):
                        status = module.main([f"{time.monotonic() + 0.3:.3f}", "--", "/bin/sleep", "30"])
                    elapsed = time.monotonic() - began
                    self.assertEqual(died, [signal.SIGTERM], stderr.getvalue())
                    self.assertEqual(status, -signal.SIGTERM)
                    self.assertEqual(
                        len(self.unproven_lines(stderr.getvalue())), 1 if refuse else 0, stderr.getvalue()
                    )
                    self.assertLess(elapsed, 0.3 + module.GRACE_SECONDS + 2)
                    if refuse:
                        # The scenario held: the command is still running.
                        os.kill(children[0].pid, 0)
                    else:
                        with self.assertRaises(ProcessLookupError):
                            os.killpg(children[0].pid, 0)

    def test_b10_echild_from_the_reap_is_never_proof(self) -> None:
        # At the deadline the command is killed for real; every waitpid after
        # the kill really reaps but answers ECHILD, so the group empties while
        # the runner never sees its own reap. Mutation: make terminate_group's
        # `if reaped: return True` unconditional: ESRCH alone proves, exit 124.
        real_killpg = os.killpg
        real_waitpid = os.waitpid
        killed: list[int] = []
        echild: list[int] = []

        def note_kill(pgid: int, signum: int) -> None:
            if signum == signal.SIGKILL:
                killed.append(pgid)
            real_killpg(pgid, signum)

        def reap_then_echild(pid: int, options: int):
            if killed and options == os.WNOHANG:
                try:
                    done, status = real_waitpid(pid, options)
                except ChildProcessError:
                    done = pid
                if done == pid:
                    echild.append(pid)
                    raise ChildProcessError(errno.ECHILD, os.strerror(errno.ECHILD))
                return done, status
            return real_waitpid(pid, options)

        with self.in_process_runner() as (module, children, died):
            stderr = io.StringIO()
            began = time.monotonic()
            with mock.patch.object(os, "killpg", note_kill), mock.patch.object(
                os, "waitpid", reap_then_echild
            ), contextlib.redirect_stderr(stderr):
                status = module.main([f"{time.monotonic() + 0.3:.3f}", "--", "/bin/sleep", "30"])
            elapsed = time.monotonic() - began
            self.assertEqual(status, 125, stderr.getvalue())
            self.assertEqual(len(self.unproven_lines(stderr.getvalue())), 1, stderr.getvalue())
            self.assertEqual(died, [])
            self.assertLess(elapsed, 0.3 + module.GRACE_SECONDS + 2)
            # The scenario held: the real reap happened and the group is empty.
            self.assertTrue(echild)
            with self.assertRaises(ChildProcessError):
                os.waitpid(children[0].pid, os.WNOHANG)
            with self.assertRaises(ProcessLookupError):
                os.killpg(children[0].pid, 0)

    def test_b6_a_stop_signal_kills_the_group_and_the_runner_dies_by_it(self) -> None:
        # Mutation: remove the install_stop_handlers() call: the runner dies
        # (or raises KeyboardInterrupt) and leaves the command's group running.
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(signal=signum.name), tempfile.TemporaryDirectory(
                prefix="bounded-run-"
            ) as temp:
                leader_file = Path(temp) / "leader.pid"
                member_file = Path(temp) / "member.pid"
                stderr_file = Path(temp) / "stderr"
                leader = None
                with stderr_file.open("w", encoding="utf-8") as stderr_sink:
                    runner = subprocess.Popen(
                        [
                            "python3",
                            str(self.RUNNER),
                            self.deadline_in(30),
                            "--",
                            "/bin/sh",
                            "-c",
                            f'echo $$ > "{leader_file}"; /bin/sleep 30 & echo $! > "{member_file}"; wait',
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=stderr_sink,
                    )
                try:
                    leader = self.wait_for_pid_file(leader_file)
                    member = self.wait_for_pid_file(member_file)
                    runner.send_signal(signum)
                    runner.wait(timeout=10)
                    stderr = stderr_file.read_text(encoding="utf-8")
                    self.assertEqual(runner.returncode, -signum, stderr)
                    self.assertEqual(self.unproven_lines(stderr), [])
                    self.assert_group_gone(leader)
                    self.assert_pid_gone(member)
                finally:
                    self.kill_group_quietly(leader)
                    if runner.poll() is None:
                        runner.kill()
                        runner.wait()

    def test_b6_ctrl_c_on_a_bash_caller_stops_the_calling_script(self) -> None:
        # SIGINT to the caller's process group (what Ctrl-C sends): the runner
        # dies by SIGINT, so bash stops instead of running its next line.
        # Mutation: remove the install_stop_handlers() call: the group survives.
        with tempfile.TemporaryDirectory(prefix="bounded-run-") as temp:
            leader_file = Path(temp) / "leader.pid"
            member_file = Path(temp) / "member.pid"
            after = Path(temp) / "after"
            script = Path(temp) / "caller.sh"
            script.write_text(
                'python3 "$1" "$2" -- /bin/sh -c \'echo $$ > "$0"; /bin/sleep 30 & echo $! > "$1"; wait\' '
                '"$3" "$4"\n'
                'echo next > "$5"\n',
                encoding="utf-8",
            )
            leader = None
            caller = subprocess.Popen(
                [
                    "bash",
                    str(script),
                    str(self.RUNNER),
                    self.deadline_in(30),
                    str(leader_file),
                    str(member_file),
                    str(after),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                leader = self.wait_for_pid_file(leader_file)
                member = self.wait_for_pid_file(member_file)
                os.killpg(caller.pid, signal.SIGINT)
                caller.wait(timeout=10)
                self.assertEqual(caller.returncode, -signal.SIGINT)
                self.assertFalse(after.exists())
                self.assert_group_gone(leader)
                self.assert_pid_gone(member)
            finally:
                self.kill_group_quietly(leader)
                with contextlib.suppress(OSError):
                    os.killpg(caller.pid, signal.SIGKILL)
                if caller.poll() is None:
                    caller.wait()

    def test_b7_a_stop_signal_ignored_at_start_stays_ignored(self) -> None:
        # Mutation: install the handlers unconditionally (drop the SIG_IGN
        # check): the runner records SIGTERM, kills the command and dies by it.
        with tempfile.TemporaryDirectory(prefix="bounded-run-") as temp:
            leader_file = Path(temp) / "leader.pid"
            stderr_file = Path(temp) / "stderr"
            leader = None
            with stderr_file.open("w", encoding="utf-8") as stderr_sink:
                runner = subprocess.Popen(
                    [
                        "/bin/sh",
                        "-c",
                        'trap "" TERM INT HUP; exec python3 "$@"',
                        "sh",
                        str(self.RUNNER),
                        self.deadline_in(30),
                        "--",
                        "/bin/sh",
                        "-c",
                        f'echo $$ > "{leader_file}"; /bin/sleep 1; exit 3',
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_sink,
                )
            try:
                leader = self.wait_for_pid_file(leader_file)
                for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                    runner.send_signal(signum)
                runner.wait(timeout=10)
                stderr = stderr_file.read_text(encoding="utf-8")
                self.assertEqual(runner.returncode, 3, stderr)
            finally:
                self.kill_group_quietly(leader)
                if runner.poll() is None:
                    runner.kill()
                    runner.wait()

    def test_b7_a_stop_signal_after_the_command_exited_returns_its_status(self) -> None:
        # Pins the order of the poll loop: the command is reaped before a
        # recorded stop signal is read, so a signal that lands once the command
        # has exited leaves its status as the result. Mutation: read the stop
        # signal before reaping: the runner kills and dies by SIGTERM instead.
        # The first tick's sleep outlasts the command (it exits, unreaped) and
        # then records SIGTERM, as if the signal landed between two polls.
        real_sleep = time.sleep

        with self.in_process_runner() as (module, children, died):

            def exit_then_signal(seconds: float) -> None:
                if not module.stop_received:
                    real_sleep(1.0)
                    module.record_stop_signal(signal.SIGTERM, None)
                real_sleep(seconds)

            with mock.patch.object(time, "sleep", exit_then_signal):
                status = module.main(
                    [f"{time.monotonic() + 10:.3f}", "--", "/bin/sh", "-c", "/bin/sleep 0.2; exit 5"]
                )
            self.assertEqual(module.stop_received, [signal.SIGTERM])
            self.assertEqual(died, [])
            self.assertEqual(status, 5)

    def test_b8_statuses_pass_through_and_pre_spawn_124_is_unchanged(self) -> None:
        # Pins existing behaviour; each case also guards a mutation in the
        # hand-back. The pre-spawn passed-deadline path and --remaining keep
        # exit 124 with no output (the proven-empty rule applies only after a
        # command was spawned).
        def run(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(
                ["python3", str(self.RUNNER), *args],
                text=True,
                capture_output=True,
                timeout=15,
                check=False,
            )

        deadline = self.deadline_in(15)
        cases = {
            "exit 0": (["/bin/sh", "-c", "exit 0"], 0),
            "exit 9": (["/bin/sh", "-c", "exit 9"], 9),
            "killed by 9": (["/bin/sh", "-c", "kill -9 $$"], 128 + signal.SIGKILL),
            "killed by 15": (["/bin/sh", "-c", "kill -15 $$"], 128 + signal.SIGTERM),
            "spawn failure": (["/nonexistent/bounded-run-command"], 127),
        }
        for name, (command, expected) in cases.items():
            with self.subTest(case=name):
                result = run(deadline, "--", *command)
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual(result.stderr, "")
        for name, args in {
            "missing separator": [deadline, "/bin/true"],
            "no command": [deadline, "--"],
            "bad deadline": ["soon", "--", "/bin/true"],
            "deadline-in zero": ["--deadline-in", "0"],
        }.items():
            with self.subTest(case=name):
                self.assertEqual(run(*args).returncode, 2)
        with tempfile.TemporaryDirectory(prefix="bounded-run-") as temp:
            marker = Path(temp) / "started"
            passed = run("0", "--", "/usr/bin/touch", str(marker))
            self.assertEqual((passed.returncode, passed.stdout, passed.stderr), (124, "", ""))
            self.assertFalse(marker.exists())
        remaining = run("--remaining", "0")
        self.assertEqual((remaining.returncode, remaining.stdout, remaining.stderr), (124, "", ""))
        ahead = run("--deadline-in", "5")
        self.assertEqual(ahead.returncode, 0)
        self.assertRegex(ahead.stdout, r"^[0-9]+\.[0-9]{3}\n$")

    def test_n2_a_command_that_exits_125_itself_prints_no_unproven_line(self) -> None:
        # Only a runner-generated 125 carries the unproven line. Mutation:
        # print the unproven line for every 125 the runner returns.
        result = subprocess.run(
            ["python3", str(self.RUNNER), self.deadline_in(10), "--", "/bin/sh", "-c", "exit 125"],
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, 125)
        self.assertEqual(self.unproven_lines(result.stderr), [])
        self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
