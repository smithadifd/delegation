#!/usr/bin/env python3
"""The launch watcher sends one FYI per idle episode for a live, unwrapped seat."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[2]
LAUNCH_SEAT = ROOT / "scripts" / "launch-seat.sh"
FIXTURES = ROOT / "scripts" / "tests" / "fixtures" / "pane-prompts"
MINUTE = 60


class IdleWatchTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="launch-seat-idle-watch-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.cwd = self.root / "cwd"
        self.watch = self.root / "watch"
        for path in (self.home, self.cwd, self.watch):
            path.mkdir()
        shutil.copy2(ROOT / "scripts" / "wait-reply.py", self.watch / "wait-reply.py")
        self.session_id = "12345678-1234-4abc-8def-123456789abc"
        slug = str(self.cwd.resolve()).replace("/", "-")
        self.project = self.home / ".claude" / "projects" / slug
        self.project.mkdir(parents=True)
        self.transcript = self.project / f"{self.session_id}.jsonl"
        self.transcript.write_text(self.line() + "\n", encoding="utf-8")
        self.notifier_log = self.root / "notifier.log"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        fake_date = self.bin / "date"
        fake_date.write_text(
            "#!/usr/bin/env bash\n"
            "if [ \"$1\" = \"-u\" ] && [ \"$2\" = \"+%s\" ] && [ -n \"${MOCK_EPOCH:-}\" ]; then\n"
            "  printf '%s\\n' \"$MOCK_EPOCH\"\n"
            "  exit 0\n"
            "fi\n"
            "exec /bin/date \"$@\"\n",
            encoding="utf-8",
        )
        fake_date.chmod(0o755)
        self.install_helper_clock()
        self.runs = 0
        self.seat_ps = None

    def install_helper_clock(self, repair_ledger: Path | None = None) -> None:
        """Put a python3 on PATH that moves the helper's clock 150 seconds on every run of it.

        The helper reads WATCH_PANE_NOW for its timestamps, so a debounce that
        spans two minutes of polls needs no wall-clock wait and no test write
        to the helper's own state files. Other python3 runs pass through.
        """
        python = shutil.which("python3")
        assert python is not None
        self.clocked_python = self.root / "clocked-python"
        counter = self.root / "helper-clock"
        base = int(time.time())
        runner = self.root / "pane-runner.py"
        runner.write_text(
            "import importlib.util, sys\n"
            "from pathlib import Path\n"
            "sys.argv = sys.argv[1:]\n"
            "spec = importlib.util.spec_from_file_location('pane', sys.argv[0])\n"
            "helper = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(helper)\n"
            "helper.LINEAGE_READ_RETRY_DELAY = 0\n"
            + (
                f"ledger = Path({str(repair_ledger)!r})\n"
                "read_bytes = Path.read_bytes\n"
                "def read_then_complete(path):\n"
                "    data = read_bytes(path)\n"
                "    if path == ledger and data and not data.endswith(b'\\n'):\n"
                "        ledger.write_bytes(data + b'\\n')\n"
                "    return data\n"
                "Path.read_bytes = read_then_complete\n"
                if repair_ledger is not None else ""
            )
            + "raise SystemExit(helper.main())\n",
            encoding="utf-8",
        )
        self.clocked_python.write_text(
            "#!/usr/bin/env bash\n"
            "case \"${1-}\" in\n"
            "  */watch-pane-prompt.py)\n"
            f"    count=$(( $(cat '{counter}' 2>/dev/null || echo 0) + 1 ))\n"
            f"    printf '%s\\n' \"$count\" >'{counter}'\n"
            f"    export WATCH_PANE_NOW=$(( {base} + count * 150 ))\n"
            f"    exec '{python}' '{runner}' \"$@\"\n"
            "    ;;\n"
            "esac\n"
            f"exec '{python}' \"$@\"\n",
            encoding="utf-8",
        )
        self.clocked_python.chmod(0o755)
        shim = self.bin / "python3"
        shim.write_text(f"#!/usr/bin/env bash\nexec '{self.clocked_python}' \"$@\"\n", encoding="utf-8")
        shim.chmod(0o755)

    @staticmethod
    def line() -> str:
        return json.dumps(
            {
                "type": "assistant",
                "message": {"role": "assistant", "usage": {"input_tokens": 1000}},
            }
        )

    def make_notifier(self, exit_code: int = 0) -> Path:
        stub = self.root / "notifier.sh"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            f"printf '%s\\n' \"$*\" >>'{self.notifier_log}'\n"
            f"exit {exit_code}\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return stub

    def age(self, minutes: float) -> float:
        t = time.time() - minutes * MINUTE
        os.utime(self.transcript, (t, t))
        return t

    def fake_cmux(self, captures: dict[str, str]) -> Path:
        """A cmux whose read-screen prints captures/<n>.txt for workspace:<n>, else fails."""
        directory = self.root / "captures"
        directory.mkdir(exist_ok=True)
        for number, fixture in captures.items():
            (directory / f"{number}.txt").write_bytes((FIXTURES / fixture).read_bytes())
        cmux = self.bin / "cmux"
        cmux.write_text(
            "#!/usr/bin/env bash\n"
            "if [ \"${1-}\" = read-screen ]; then\n"
            "  workspace=''\n"
            "  while [ \"$#\" -gt 0 ]; do\n"
            "    if [ \"$1\" = --workspace ]; then workspace=\"$2\"; break; fi\n"
            "    shift\n"
            "  done\n"
            f"  capture='{directory}'/\"${{workspace#workspace:}}.txt\"\n"
            "  if [ -f \"$capture\" ]; then cat \"$capture\"; exit 0; fi\n"
            "  echo 'pane unavailable' >&2\n"
            "  exit 1\n"
            "fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        cmux.chmod(0o755)
        return cmux

    def add_lineage(self) -> None:
        """Record idle-seat (workspace:7) and its continuation idle-seat-2 (workspace:8)."""
        cwd = str(self.cwd.resolve())
        stamp = "2026-10-22T12:00:00Z"
        rows = [
            ("idle-seat", "ROLL", "workspace:7", "4200", "/tmp/brief.md"),
            ("idle-seat-2", "continuation", "workspace:8", "4300", "/tmp/handoff-idle-seat.txt"),
        ]
        with (self.watch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
            for label, _, workspace, pid, _ in rows:
                stream.write(
                    "\t".join(
                        [stamp, "launch", label, "claude", cwd, workspace, "-", pid,
                         "workspace", "-", "-", "-", "-"]
                    )
                    + "\n"
                )
        with (self.watch / "launch-ledger.tsv").open("a", encoding="utf-8") as stream:
            for _, kind, workspace, pid, brief in rows:
                stream.write(
                    "\t".join(
                        [stamp, kind, "claude", "claude-opus-5-5", "medium", cwd, brief,
                         workspace, pid, "launched", "-", "-"]
                    )
                    + "\n"
                )
        # The launch row makes the watcher check the recorded seat pid.
        self.seat_ps = self.bin / "seat-ps"
        self.seat_ps.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        self.seat_ps.chmod(0o755)

    def start(
        self,
        notifier: Path | None = None,
        mock_epoch: int | None = None,
        captures: dict[str, str] | None = None,
        workspace: bool = True,
    ) -> subprocess.Popen[str]:
        if workspace and captures is None:
            # The idle FYI needs every pane of a recorded lineage clear.
            if self.seat_ps is None:
                self.add_lineage()
            captures = {"7": "busy.txt", "8": "busy.txt"}
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{self.bin}:{env.get('PATH', '')}",
                "CLAUDE_TRANSCRIPT_PATH": str(self.transcript),
                "HOME": str(self.home),
                "LAUNCH_SEAT_NEEDS_ANDREW": str(notifier or self.make_notifier()),
            }
        )
        if mock_epoch is not None:
            env["MOCK_EPOCH"] = str(mock_epoch)
        if self.seat_ps is not None:
            env["LAUNCH_SEAT_PS"] = str(self.seat_ps)
        pane_args: list[str] = []
        if captures is not None:
            pane_args = [
                "--cmux",
                str(self.fake_cmux(captures)),
                "--workspace",
                "workspace:7",
                "--ready-file",
                str(self.root / f"watcher-{self.runs + 1}.ready"),
            ]
        self.runs += 1
        out = open(self.root / f"stdout-{self.runs}.txt", "w", encoding="utf-8")
        err = open(self.root / f"stderr-{self.runs}.txt", "w", encoding="utf-8")
        self.addCleanup(out.close)
        self.addCleanup(err.close)
        process = subprocess.Popen(
            [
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
                "idle-seat",
                "--harness",
                "claude",
                "--model",
                "claude-opus-5",
                "--cwd",
                str(self.cwd),
                *pane_args,
            ],
            cwd=ROOT,
            env=env,
            text=True,
            stdout=out,
            stderr=err,
            start_new_session=captures is not None,
        )
        if captures is not None:
            # Registered first so it runs last: terminating only the bash
            # watcher can leave its helper child writing into the scratch.
            self.addCleanup(self.stop_group, process)
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process: subprocess.Popen[str]) -> None:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)

    @staticmethod
    def stop_group(process: subprocess.Popen[str]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            # ESRCH: the group is gone. macOS answers EPERM when only zombies
            # remain, so nothing in the group can still write.
            return
        if process.poll() is None:
            process.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.killpg(process.pid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.05)

    def context_rows(self) -> int:
        path = self.watch / "context.tsv"
        if not path.exists():
            return 0
        return len(path.read_text(encoding="utf-8").splitlines())

    def ticks(self, count: int) -> None:
        """Wait until the watcher has appended `count` more context rows."""
        target = self.context_rows() + count
        deadline = time.monotonic() + 30
        while self.context_rows() < target:
            if time.monotonic() > deadline:
                self.fail(f"watcher did not reach {target} context rows")
            time.sleep(0.1)

    def fyis(self) -> list[str]:
        if not self.notifier_log.exists():
            return []
        return self.notifier_log.read_text(encoding="utf-8").splitlines()

    def wait_for_fyis(self, count: int) -> None:
        deadline = time.monotonic() + 30
        while len(self.fyis()) < count:
            if time.monotonic() > deadline:
                self.fail(f"expected {count} FYI(s), saw {self.fyis()!r}")
            time.sleep(0.1)

    def test_idle_transcript_sends_exactly_one_director_fyi(self) -> None:
        self.age(50)
        self.start()
        self.ticks(4)
        lines = self.fyis()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("--fyi", lines[0])
        self.assertIn("idle-seat", lines[0])
        self.assertIn("--source", lines[0])
        self.assertFalse((self.watch / "WRAP").exists())
        self.assertFalse((self.watch / "STOP").exists())

    def test_transcript_under_forty_five_minutes_sends_nothing(self) -> None:
        self.age(40)
        self.start()
        self.ticks(4)
        self.assertEqual(self.fyis(), [])

    def test_advancing_transcript_resets_the_episode(self) -> None:
        self.age(50)
        self.start()
        self.wait_for_fyis(1)
        with self.transcript.open("a", encoding="utf-8") as handle:
            handle.write(self.line() + "\n")
        self.ticks(3)
        self.assertEqual(len(self.fyis()), 1, self.fyis())
        self.age(50)
        self.ticks(3)
        self.assertEqual(len(self.fyis()), 2, self.fyis())

    def test_wrap_file_suppresses_the_idle_fyi(self) -> None:
        (self.watch / "WRAP").write_text("WRAP\n", encoding="utf-8")
        self.age(50)
        self.start()
        self.ticks(4)
        self.assertEqual(self.fyis(), [])

    def test_stop_file_suppresses_the_idle_fyi(self) -> None:
        (self.watch / "STOP").write_text("STOP\n", encoding="utf-8")
        self.age(50)
        self.start()
        self.ticks(4)
        self.assertEqual(self.fyis(), [])

    def test_rearmed_watcher_does_not_repeat_the_same_episode(self) -> None:
        self.age(50)
        first = self.start()
        self.wait_for_fyis(1)
        self.stop(first)
        self.start()
        self.ticks(4)
        self.assertEqual(len(self.fyis()), 1, self.fyis())

    def test_subagent_activity_counts_as_live(self) -> None:
        self.age(50)
        subagents = self.project / self.session_id / "subagents"
        subagents.mkdir(parents=True)
        (subagents / "agent-1.jsonl").write_text(self.line() + "\n", encoding="utf-8")
        self.start()
        self.ticks(4)
        self.assertEqual(self.fyis(), [])

    def test_failing_notifier_is_attempted_once_and_does_not_stop_the_watcher(self) -> None:
        self.age(50)
        process = self.start(self.make_notifier(exit_code=1))
        self.wait_for_fyis(1)
        self.ticks(4)
        self.assertEqual(len(self.fyis()), 1, self.fyis())
        self.assertIsNone(process.poll())
        self.assertFalse((self.watch / "WRAP").exists())
        self.assertFalse((self.watch / "STOP").exists())

    def test_idle_watch_writes_no_stdout(self) -> None:
        self.age(50)
        process = self.start()
        self.ticks(4)
        self.assertEqual(len(self.fyis()), 1, self.fyis())
        self.stop(process)
        stdout = (self.root / "stdout-1.txt").read_text(encoding="utf-8")
        self.assertIn("context", stdout)
        self.assertNotIn("transcript idle", stdout)
        self.assertNotIn("--fyi", stdout)
        self.assertNotIn("not wrapped", stdout)

    def test_symlink_marker_is_not_followed(self) -> None:
        target = self.root / "elsewhere.txt"
        target.write_text("keep\n", encoding="utf-8")
        (self.watch / "idle-fyi.mtime").symlink_to(target)
        self.age(50)
        self.start()
        self.ticks(4)
        self.assertEqual(self.fyis(), [])
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")

    SUPPRESSED = (
        "launch-seat watch: idle marker not writable for idle-seat; idle FYI suppressed"
    )

    def stderr_lines(self, run: int = 1) -> list[str]:
        return (self.root / f"stderr-{run}.txt").read_text(encoding="utf-8").splitlines()

    def test_directory_marker_sends_no_fyi_and_warns_once(self) -> None:
        (self.watch / "idle-fyi.mtime").mkdir()
        self.age(50)
        self.start()
        self.ticks(5)
        self.assertEqual(self.fyis(), [])
        self.assertFalse((self.watch / "WRAP").exists())
        self.assertFalse((self.watch / "STOP").exists())
        # The only stderr line is the suppression notice, once: no repeated
        # shell redirection errors from the unwritable marker either.
        self.assertEqual(self.stderr_lines(), [self.SUPPRESSED])

    def test_read_only_stale_marker_sends_no_fyi(self) -> None:
        marker = self.watch / "idle-fyi.mtime"
        marker.write_text("1\n", encoding="utf-8")
        marker.chmod(0o444)
        self.age(50)
        self.start()
        self.ticks(5)
        self.assertEqual(self.fyis(), [])
        self.assertEqual(marker.read_text(encoding="utf-8"), "1\n")

    def test_marker_becoming_writable_sends_exactly_one_fyi(self) -> None:
        marker = self.watch / "idle-fyi.mtime"
        marker.mkdir()
        self.age(50)
        self.start()
        self.ticks(3)
        self.assertEqual(self.fyis(), [])
        marker.rmdir()
        self.wait_for_fyis(1)
        self.ticks(3)
        self.assertEqual(len(self.fyis()), 1, self.fyis())

    def test_threshold_boundary_is_forty_five_minutes(self) -> None:
        # Pin both sides of the boundary; scheduler delays must not age the
        # transcript between setup and the watcher's first measurement.
        epoch = 1_000_000
        os.utime(self.transcript, (epoch - 2699, epoch - 2699))
        process = self.start(mock_epoch=epoch)
        self.ticks(2)
        self.stop(process)
        self.assertEqual(self.fyis(), [])

        os.utime(self.transcript, (epoch - 2700, epoch - 2700))
        (self.watch / "idle-fyi.mtime").unlink(missing_ok=True)
        self.start(mock_epoch=epoch)
        self.wait_for_fyis(1)
        self.ticks(3)
        self.assertEqual(len(self.fyis()), 1, self.fyis())

    def test_threshold_boundary_2699_seconds_does_not_fire(self) -> None:
        epoch = 1_000_000
        t = epoch - 2699
        os.utime(self.transcript, (t, t))
        process = self.start(mock_epoch=epoch)
        self.ticks(2)
        self.stop(process)
        self.assertEqual(self.fyis(), [])

    def test_threshold_boundary_2700_seconds_fires(self) -> None:
        epoch = 1_000_000
        t = epoch - 2700
        os.utime(self.transcript, (t, t))
        process = self.start(mock_epoch=epoch)
        self.wait_for_fyis(1)
        self.ticks(2)
        self.stop(process)
        self.assertEqual(len(self.fyis()), 1, self.fyis())

    def test_threshold_boundary_2701_seconds_fires(self) -> None:
        epoch = 1_000_000
        t = epoch - 2701
        os.utime(self.transcript, (t, t))
        process = self.start(mock_epoch=epoch)
        self.wait_for_fyis(1)
        self.ticks(2)
        self.stop(process)
        self.assertEqual(len(self.fyis()), 1, self.fyis())

    # --- the pane status holds the idle FYI ---------------------------------

    def idle_fyis(self) -> list[str]:
        return [line for line in self.fyis() if "transcript idle" in line]

    def pane_episodes_log(self) -> str:
        path = self.watch / "pane-episodes.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def test_open_prompt_holds_the_idle_fyi(self) -> None:
        self.age(50)
        self.start(captures={"7": "permission-3m41.txt"})
        self.ticks(4)
        self.assertEqual(self.idle_fyis(), [])
        prompts = [line for line in self.fyis() if "is waiting on a permission_auto_deny prompt" in line]
        self.assertEqual(len(prompts), 1, self.fyis())
        self.assertIn("\tpane_blocked\tworkspace:7 permission_auto_deny ", self.pane_episodes_log())

    def test_unreadable_pane_holds_the_idle_fyi(self) -> None:
        self.age(50)
        self.start(captures={})
        self.ticks(4)
        self.assertEqual(self.idle_fyis(), [])
        pings = [line for line in self.fyis() if "pane cannot be read (capture_failed) on workspace:7" in line]
        self.assertEqual(len(pings), 1, self.fyis())

    def test_unremovable_pane_status_holds_the_idle_fyi(self) -> None:
        (self.watch / ".pane-status").mkdir()
        self.age(50)
        self.start(captures={"7": "busy.txt"})
        self.ticks(4)
        self.assertEqual(self.idle_fyis(), [])
        self.assertIn(
            "launch-seat watch: idle-seat pane unknown (status_stale) on workspace:7; idle FYI held",
            self.stderr_lines(),
        )
        self.assertIn("\tpane_unknown\twatcher status_stale - workspace:7", self.pane_episodes_log())

    def test_clear_pane_sends_the_idle_fyi(self) -> None:
        self.add_lineage()
        self.age(50)
        self.start(captures={"7": "busy.txt", "8": "busy.txt"})
        self.wait_for_fyis(1)
        self.ticks(3)
        self.assertEqual(len(self.idle_fyis()), 1, self.fyis())
        self.assertEqual(len(self.fyis()), 1, self.fyis())

    def test_lineage_prompt_holds_the_idle_fyi(self) -> None:
        self.add_lineage()
        self.age(50)
        self.start(captures={"7": "busy.txt", "8": "permission-3m41.txt"})
        self.ticks(4)
        self.assertEqual(self.idle_fyis(), [])
        prompts = [line for line in self.fyis() if "is waiting on a permission_auto_deny prompt" in line]
        self.assertEqual(len(prompts), 1, self.fyis())
        self.assertIn("\tpane_blocked\tworkspace:8 permission_auto_deny ", self.pane_episodes_log())

    def test_lineage_unreadable_pane_holds_the_idle_fyi(self) -> None:
        self.add_lineage()
        self.age(50)
        self.start(captures={"7": "busy.txt"})
        self.ticks(4)
        self.assertEqual(self.idle_fyis(), [])
        pings = [line for line in self.fyis() if "pane cannot be read (capture_failed) on workspace:8" in line]
        self.assertEqual(len(pings), 1, self.fyis())


    def test_torn_then_whole_lineage_sends_no_lineage_ping(self) -> None:
        self.add_lineage()
        ledger = self.watch / "launch-ledger.tsv"
        ledger.write_bytes(ledger.read_bytes().rstrip(b"\n"))
        self.install_helper_clock(repair_ledger=ledger)
        self.age(50)
        self.start(captures={"7": "busy.txt", "8": "busy.txt"})
        self.wait_for_fyis(1)
        self.ticks(3)
        pings = [line for line in self.fyis() if "lineage scan is incomplete" in line]
        self.assertEqual(pings, [], "transient torn ledger sent a lineage ping")
        self.assertEqual(len(self.idle_fyis()), 1, self.fyis())
        self.assertNotIn("\tpane_unknown\t", self.pane_episodes_log())

    def test_persistently_torn_lineage_still_pings_once(self) -> None:
        self.add_lineage()
        ledger = self.watch / "launch-ledger.tsv"
        ledger.write_bytes(ledger.read_bytes().rstrip(b"\n"))
        self.age(50)
        self.start(captures={"7": "busy.txt", "8": "busy.txt"})
        self.ticks(5)
        pings = [line for line in self.fyis() if "lineage scan is incomplete" in line]
        self.assertEqual(len(pings), 1, "persistently torn ledger did not ping exactly once")
        self.assertEqual(self.idle_fyis(), [])
        self.assertIn("\tpane_unknown\tlineage lineage_unreadable -", self.pane_episodes_log())

    def record_ack(self, label: str = "idle-seat", successor: str = "idle-seat-2") -> None:
        """The ack row accept-handoff writes before it types /quit."""
        fields = ["2026-10-22T12:30:00Z", "ack", label, *["-"] * 7, successor, "-", "-"]
        with (self.watch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
            stream.write("\t".join(fields) + "\n")

    def record_quit_sent(self, label: str = "idle-seat") -> None:
        """The row the retire path writes right after it typed /quit."""
        fields = ["2026-10-22T12:30:05Z", "quit-sent", label, *["-"] * 10]
        with (self.watch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
            stream.write("\t".join(fields) + "\n")

    def exit_dialog_pings(self) -> list[str]:
        return [line for line in self.fyis() if "is waiting on a exit_background_work prompt" in line]

    def test_exit_dialog_pings_once_and_the_watcher_keeps_watching(self) -> None:
        self.add_lineage()
        process = self.start(captures={"7": "exit-background-work.txt", "8": "busy.txt"})
        self.ticks(4)
        self.assertIsNone(process.poll(), "the watcher stopped without a retire")
        self.assertEqual(len(self.exit_dialog_pings()), 1, self.fyis())
        self.assertNotIn("dialog_unparsed", "\n".join(self.fyis()))

    def test_an_ack_row_alone_leaves_the_pings_on(self) -> None:
        self.add_lineage()
        self.record_ack()
        process = self.start(captures={"7": "permission-3m41.txt", "8": "busy.txt"})
        self.ticks(4)
        self.assertIsNone(process.poll(), "an ack row ended the watch")
        prompts = [line for line in self.fyis() if "permission" in line or "prompt" in line]
        self.assertEqual(len(prompts), 1, self.fyis())

    def test_a_retiring_seat_sends_no_ping_and_the_watch_still_ends_on_its_receipt(self) -> None:
        self.add_lineage()
        self.record_ack()
        self.record_quit_sent()
        process = self.start(captures={"7": "exit-background-work.txt", "8": "busy.txt"})
        self.ticks(4)
        self.assertIsNone(process.poll(), "the retire ack ended the watch early")
        self.assertEqual(self.fyis(), [], "a retiring seat's watcher still pinged the owner")
        (self.watch / "retired-idle-seat.txt").write_text("workspace closed\n", encoding="utf-8")
        self.assertEqual(process.wait(timeout=30), 0)
        self.assertIn("retired: workspace closed", (self.root / "stdout-1.txt").read_text(encoding="utf-8"))
        self.assertEqual(self.fyis(), [], "a retiring seat's watcher pinged the owner")
        stood_down = "launch-seat watch: retire started for idle-seat; owner pings stood down"
        self.assertEqual(self.stderr_lines().count(stood_down), 1, self.stderr_lines())
        self.assertIn("\tpane_blocked\tworkspace:7 exit_background_work ", self.pane_episodes_log())

    def record_quit_refused(self, label: str = "idle-seat") -> None:
        """The row the retire path writes when it refuses after /quit."""
        fields = ["2026-10-22T12:30:09Z", "quit-refused", label, "launch_seat_retire_stop_timeout", *["-"] * 9]
        with (self.watch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
            stream.write("\t".join(fields) + "\n")

    def test_a_refused_retire_gives_the_pings_back_for_the_open_dialog(self) -> None:
        self.add_lineage()
        self.record_ack()
        self.record_quit_sent()
        process = self.start(captures={"7": "exit-background-work.txt", "8": "busy.txt"})
        self.ticks(3)
        self.assertEqual(self.fyis(), [], "a retiring seat's watcher pinged the owner")
        self.record_quit_refused()
        self.ticks(4)
        self.assertIsNone(process.poll(), "the refused retire ended the watch")
        self.assertEqual(len(self.exit_dialog_pings()), 1, self.fyis())

    def test_a_watcher_with_an_unreadable_lifecycle_ledger_keeps_pinging(self) -> None:
        self.add_lineage()
        self.record_ack()
        self.record_quit_sent()
        with (self.watch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
            stream.write("a line cut short with no newline")
        process = self.start(captures={"7": "exit-background-work.txt", "8": "busy.txt"})
        self.ticks(4)
        self.assertIsNone(process.poll(), "an unreadable ledger stood the watcher down")
        self.assertEqual(len(self.exit_dialog_pings()), 1, self.fyis())

    def test_context_watch_without_workspace_holds_the_idle_fyi(self) -> None:
        self.stub_helper("real")
        self.add_lineage()
        self.age(50)
        self.start(workspace=False)
        self.ticks(4)
        self.assertEqual(self.idle_fyis(), [])
        self.assertEqual(
            self.stderr_lines().count(
                "launch-seat watch: idle-seat pane unknown (no_workspace) on -; idle FYI held"
            ),
            1,
            self.stderr_lines(),
        )
        self.assertEqual(self.pane_episodes_log(), "")
        self.assertEqual(self.fyis(), [], "a watch without --workspace was pinged")
        holds = [call for call in self.helper_calls() if "--record-hold" in call]
        self.assertEqual(holds, [], "a watch without --workspace ran the record mode")

    def assert_damaged_ledger_holds_the_idle_fyi(
        self, damage, ledger_name: str = "launch-ledger.tsv"
    ) -> None:
        self.add_lineage()
        damage(self.watch / ledger_name)
        self.age(50)
        self.start()
        self.ticks(4)
        self.assertEqual(self.idle_fyis(), [])
        self.assertIn(
            "launch-seat watch: idle-seat pane unknown (lineage_unreadable) on workspace:7; idle FYI held",
            self.stderr_lines(),
        )
        self.assertIn("\tpane_unknown\tlineage lineage_unreadable - ", self.pane_episodes_log())
        pings = [line for line in self.fyis() if "lineage scan is incomplete (lineage_unreadable)" in line]
        self.assertEqual(len(pings), 1, self.fyis())

    def test_missing_lineage_ledger_holds_the_idle_fyi(self) -> None:
        self.assert_damaged_ledger_holds_the_idle_fyi(lambda path: path.unlink())

    def test_unreadable_lineage_ledger_holds_the_idle_fyi(self) -> None:
        def damage(path: Path) -> None:
            path.unlink()
            path.mkdir()

        self.assert_damaged_ledger_holds_the_idle_fyi(damage)

    def test_undecodable_lineage_ledger_holds_the_idle_fyi(self) -> None:
        self.assert_damaged_ledger_holds_the_idle_fyi(
            lambda path: path.write_bytes(path.read_bytes() + b"\xff\xfe\x00\x01garbage\n")
        )

    def test_truncated_lineage_ledger_holds_the_idle_fyi(self) -> None:
        def damage(path: Path) -> None:
            data = path.read_bytes()
            path.write_bytes(data[: data.rfind(b"workspace:8")])

        self.assert_damaged_ledger_holds_the_idle_fyi(damage)

    @staticmethod
    def drop_successor_launch(path: Path) -> None:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        path.write_text(
            "".join(line for line in lines if "\tworkspace:8\t" not in line), encoding="utf-8"
        )

    def test_lifecycle_only_close_launch_holds_the_idle_fyi(self) -> None:
        # idle-seat has no numbered successors, so the lineage's own CLOSE label
        # is the launch the name rules place in it without a ledger brief.
        def add_close_launch(path: Path) -> None:
            with path.open("a", encoding="utf-8") as stream:
                stream.write(
                    "\t".join(
                        ["2026-10-22T12:00:00Z", "launch", "close-idle-seat", "claude",
                         str(self.cwd.resolve()), "workspace:9", "-", "4500",
                         "workspace", "-", "-", "-", "-"]
                    )
                    + "\n"
                )

        self.assert_damaged_ledger_holds_the_idle_fyi(add_close_launch, "seat-lifecycle.tsv")

    def test_ledger_only_successor_launch_holds_the_idle_fyi(self) -> None:
        self.assert_damaged_ledger_holds_the_idle_fyi(
            self.drop_successor_launch, "seat-lifecycle.tsv"
        )


    # --- the watcher's own holds are recorded and pinged ---------------------

    WATCHER_PING = "watcher cannot read its own pane status"
    HELPER_FAILED = "launch-seat watch: idle-seat pane unknown (helper_failed) on workspace:7; idle FYI held"

    def stub_helper(self, mode: str) -> None:
        """Put a python3 on PATH whose watch-pane-prompt.py runs follow `mode`.

        `fail`: a scan exits 2 and writes no status; `all-fail`: every run exits 1;
        `bogus` / `clear` / `unknown`: a scan writes that status (`unknown` with
        reason capture_failed); `real`: the real helper. A --record-hold run
        reaches the real helper unless the mode is `all-fail`.
        """
        self.helper_mode = self.root / "helper-mode"
        self.helper_calls_log = self.root / "helper-calls"
        self.set_helper_mode(mode)
        stub = self.bin / "python3"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            "case \"${1-}\" in\n"
            "  */watch-pane-prompt.py)\n"
            f"    printf '%s\\n' \"$*\" >>'{self.helper_calls_log}'\n"
            f"    mode=$(cat '{self.helper_mode}')\n"
            "    record=0 status='' previous=''\n"
            "    for arg in \"$@\"; do\n"
            "      [ \"$arg\" != --record-hold ] || record=1\n"
            "      [ \"$previous\" != --status-file ] || status=$arg\n"
            "      previous=$arg\n"
            "    done\n"
            "    case \"$mode\" in\n"
            "      all-fail) exit 1 ;;\n"
            "      fail) [ \"$record\" -eq 1 ] || exit 2 ;;\n"
            "      bogus) [ \"$record\" -eq 1 ] || { printf 'bogus\\tx\\ty\\n' >\"$status\"; exit 0; } ;;\n"
            "      clear) [ \"$record\" -eq 1 ] || { printf 'clear\\t-\\tworkspace:7\\n' >\"$status\"; exit 0; } ;;\n"
            "      unknown) [ \"$record\" -eq 1 ] || { printf 'unknown\\tcapture_failed\\tworkspace:7\\n' >\"$status\"; exit 0; } ;;\n"
            "    esac\n"
            "    ;;\n"
            "esac\n"
            f"exec '{self.clocked_python}' \"$@\"\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)

    def set_helper_mode(self, mode: str) -> None:
        self.helper_mode.write_text(mode + "\n", encoding="utf-8")

    def helper_calls(self) -> list[str]:
        if not self.helper_calls_log.exists():
            return []
        return self.helper_calls_log.read_text(encoding="utf-8").splitlines()

    def clear_calls(self) -> list[str]:
        return [call for call in self.helper_calls() if "--record-hold clear" in call]

    def episode_lines(self, key: str) -> list[str]:
        return [
            line
            for line in self.pane_episodes_log().splitlines()
            if line.split("\t")[2:3] and line.split("\t")[2].startswith(f"{key} ")
        ]

    def watcher_pings(self) -> list[str]:
        return [line for line in self.fyis() if self.WATCHER_PING in line]

    def wait_for_idle_fyi(self) -> None:
        deadline = time.monotonic() + 30
        while not self.idle_fyis():
            if time.monotonic() > deadline:
                self.fail(f"expected an idle FYI, saw {self.fyis()!r}")
            time.sleep(0.1)

    def test_failed_helper_hold_is_recorded_and_pinged_once(self) -> None:
        self.stub_helper("fail")
        self.age(50)
        self.start()
        self.ticks(4)
        self.assertEqual(self.idle_fyis(), [])
        self.assertIn(self.HELPER_FAILED, self.stderr_lines())
        records = self.episode_lines("watcher")
        self.assertEqual(len(records), 1, self.pane_episodes_log())
        self.assertIn("\tpane_unknown\twatcher helper_failed - workspace:7", records[0])
        pings = self.watcher_pings()
        self.assertEqual(len(pings), 1, self.fyis())
        self.assertIn("(helper_failed)", pings[0])

    def test_unreadable_helper_status_hold_is_recorded(self) -> None:
        self.stub_helper("bogus")
        self.age(50)
        self.start()
        self.ticks(3)
        self.assertEqual(self.idle_fyis(), [])
        self.assertIn("\tpane_unknown\twatcher status_unreadable - workspace:7", self.pane_episodes_log())

    def test_end_of_a_watcher_hold_is_recorded_once(self) -> None:
        self.stub_helper("fail")
        self.age(50)
        self.start()
        self.ticks(3)
        self.assertEqual(self.idle_fyis(), [])
        self.set_helper_mode("real")
        self.wait_for_idle_fyi()
        records = self.episode_lines("watcher")
        self.assertIn("\tpane_clear\twatcher helper_failed -", records[-1], self.pane_episodes_log())
        self.assertEqual(len(self.clear_calls()), 1, self.helper_calls())
        log = self.pane_episodes_log()
        self.ticks(2)
        self.assertEqual(len(self.clear_calls()), 1, self.helper_calls())
        self.assertEqual(self.pane_episodes_log(), log)
        self.assertEqual(len(self.idle_fyis()), 1, self.fyis())

    def test_unrecordable_hold_pings_directly_once(self) -> None:
        self.stub_helper("all-fail")
        self.age(50)
        self.start()
        self.ticks(4)
        self.assertEqual(self.idle_fyis(), [])
        self.assertEqual(self.stderr_lines().count(self.HELPER_FAILED), 1, self.stderr_lines())
        self.assertEqual(len(self.fyis()), 1, self.fyis())
        self.assertIn(f"{self.WATCHER_PING} (helper_failed)", self.fyis()[0])
        self.assertEqual(self.pane_episodes_log(), "")

    def test_clear_helper_status_records_no_watcher_hold(self) -> None:
        # A watcher closes any `watcher` hold left open on its scratch, so its
        # first healthy poll makes one clear call; with no open record that
        # call writes nothing.
        self.stub_helper("clear")
        self.age(50)
        self.start()
        self.wait_for_fyis(1)
        self.ticks(3)
        self.assertEqual(len(self.idle_fyis()), 1, self.fyis())
        self.assertEqual(len(self.fyis()), 1, self.fyis())
        self.assertEqual(self.episode_lines("watcher"), [])
        holds = [call for call in self.helper_calls() if "--record-hold" in call]
        self.assertEqual(holds, self.clear_calls(), self.helper_calls())
        self.assertEqual(len(self.clear_calls()), 1, self.helper_calls())

    def test_a_restarted_watcher_closes_the_hold_an_earlier_one_recorded(self) -> None:
        self.stub_helper("fail")
        self.age(50)
        first = self.start()
        self.ticks(3)
        self.assertIn("\tpane_unknown\twatcher helper_failed -", self.episode_lines("watcher")[-1])
        self.stop_group(first)
        self.set_helper_mode("real")
        self.start()
        self.wait_for_idle_fyi()
        records = self.episode_lines("watcher")
        self.assertIn("\tpane_clear\twatcher helper_failed -", records[-1], self.pane_episodes_log())

    NO_WORKSPACE = "launch-seat watch: idle-seat pane unknown (no_workspace) on -; idle FYI held"

    def open_a_watcher_hold(self) -> None:
        """A watcher whose helper fails records a `watcher` hold, pings it once, and stops."""
        self.stub_helper("fail")
        self.age(50)
        first = self.start()
        self.ticks(3)
        self.assertIn(
            "\tpane_unknown\twatcher helper_failed - workspace:7", self.episode_lines("watcher")[-1]
        )
        self.assertEqual(len(self.watcher_pings()), 1, self.fyis())
        self.stop_group(first)

    def test_a_watcher_without_a_workspace_never_closes_an_earlier_hold(self) -> None:
        self.open_a_watcher_hold()
        self.start(workspace=False)
        self.ticks(3)
        self.assertIn(
            "\tpane_unknown\twatcher helper_failed -",
            self.episode_lines("watcher")[-1],
            self.pane_episodes_log(),
        )
        self.assertEqual(self.clear_calls(), [], self.helper_calls())
        self.assertEqual(self.idle_fyis(), [])
        self.assertEqual(len(self.watcher_pings()), 1, self.fyis())
        self.assertEqual(self.stderr_lines(2).count(self.NO_WORKSPACE), 1, self.stderr_lines(2))

    def test_the_next_watcher_with_a_workspace_closes_the_hold_the_no_workspace_one_left(self) -> None:
        self.open_a_watcher_hold()
        # A watch without --workspace is not its own process group, so it is
        # stopped as the process it is.
        second = self.start(workspace=False)
        self.ticks(3)
        self.assertEqual(self.clear_calls(), [], self.helper_calls())
        self.stop(second)
        self.set_helper_mode("real")
        self.start()
        self.wait_for_idle_fyi()
        self.assertIn(
            "\tpane_clear\twatcher helper_failed -",
            self.episode_lines("watcher")[-1],
            self.pane_episodes_log(),
        )
        self.assertEqual(len(self.clear_calls()), 1, self.helper_calls())
        self.assertEqual(len(self.idle_fyis()), 1, self.fyis())

    def test_a_watcher_without_a_workspace_makes_no_clear_call_on_a_closed_record(self) -> None:
        self.open_a_watcher_hold()
        self.set_helper_mode("real")
        second = self.start()
        self.wait_for_idle_fyi()
        self.assertIn("\tpane_clear\twatcher helper_failed -", self.episode_lines("watcher")[-1])
        self.stop_group(second)
        log = self.pane_episodes_log()
        self.start(workspace=False)
        self.ticks(3)
        self.assertEqual(len(self.clear_calls()), 1, self.helper_calls())
        self.assertEqual(self.pane_episodes_log(), log)

    def test_a_status_read_that_is_not_clear_still_closes_the_watcher_hold(self) -> None:
        self.open_a_watcher_hold()
        self.set_helper_mode("unknown")
        self.start()
        self.ticks(3)
        self.assertIn(
            "\tpane_clear\twatcher helper_failed -",
            self.episode_lines("watcher")[-1],
            self.pane_episodes_log(),
        )
        self.assertEqual(len(self.clear_calls()), 1, self.helper_calls())
        self.assertEqual(self.idle_fyis(), [])
        unknown = "launch-seat watch: idle-seat pane unknown (capture_failed) on workspace:7; idle FYI held"
        self.assertEqual(self.stderr_lines(2).count(unknown), 1, self.stderr_lines(2))

    def test_a_watcher_without_a_workspace_leaves_a_torn_episode_log_alone(self) -> None:
        self.stub_helper("real")
        self.add_lineage()
        torn = b"2026-10-22T00:00:00Z\tpane_unknown\twatcher helper_fa"
        (self.watch / "pane-episodes.log").write_bytes(torn)
        self.age(50)
        self.start(workspace=False)
        self.ticks(3)
        self.assertEqual((self.watch / "pane-episodes.log").read_bytes(), torn)
        self.assertEqual(self.idle_fyis(), [])

    def test_an_unrecordable_hold_that_recurs_pings_directly_again(self) -> None:
        self.stub_helper("all-fail")
        self.age(50)
        self.start()
        self.ticks(3)
        self.assertEqual(len(self.watcher_pings()), 1, self.fyis())
        self.set_helper_mode("clear")
        self.wait_for_idle_fyi()
        self.set_helper_mode("all-fail")
        self.ticks(3)
        pings = self.watcher_pings()
        self.assertEqual(len(pings), 2, self.fyis())
        self.assertIn(f"{self.WATCHER_PING} (helper_failed)", pings[1])

    def test_unusable_episode_state_still_reaches_the_owner(self) -> None:
        # A directory where the helper keeps its unknown-pane episode state: every
        # scan is unknown (episode_state_failed) and the helper cannot debounce a
        # ping, so the launcher pings directly, once for the whole hold.
        (self.watch / ".pane-unknown-episodes").mkdir()
        self.age(50)
        self.start()
        self.ticks(6)
        self.assertEqual(self.idle_fyis(), [])
        pings = self.watcher_pings()
        self.assertEqual(len(pings), 1, self.fyis())
        self.assertIn("(episode_state_failed)", pings[0])

    def test_undecodable_episode_state_pings_once_for_the_hold(self) -> None:
        # The helper's episode state is not valid UTF-8, so it cannot debounce a
        # ping: every unknown poll reports episode_state_failed and the launcher
        # pings directly, once for the whole hold (as for a directory).
        (self.watch / ".pane-unknown-episodes").write_bytes(b"workspace:1\t\xff\xfe\x00\n")
        self.age(50)
        self.start()
        self.ticks(6)
        self.assertEqual(self.idle_fyis(), [])
        pings = self.watcher_pings()
        self.assertEqual(len(pings), 1, self.fyis())
        self.assertIn("(episode_state_failed)", pings[0])


if __name__ == "__main__":
    unittest.main()
