import json
import argparse
import contextlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import lane_process
import lane_result


class StopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.scratch = Path(self.temp.name)

    def launch(self, program):
        output = self.scratch / "output"
        return subprocess.Popen([sys.executable, str(ROOT / "scripts/lane_process.py"),
                                 "run", "--scratch", str(self.scratch), "--id", "A",
                                 "--kind", "build", "--round", "1", "--output", str(output),
                                 "--", sys.executable, "-c", program])

    def wait_for_members(self, count):
        path = self.scratch / "lane-processes/A-build-r1.json"
        until = time.monotonic() + 5
        while time.monotonic() < until:
            if path.exists():
                data = json.loads(path.read_text())
                if len(data["members"]) >= count:
                    return data
            time.sleep(0.05)
        self.fail(f"AssertionError: expected {count} recorded process identities")

    def test_term_resistant_child_is_stopped(self):
        parent = self.launch("import signal,subprocess,time; "
                             "subprocess.Popen(['sh','-c','trap \"\" TERM; sleep 30']); time.sleep(30)")
        try:
            self.wait_for_members(3)
            result = subprocess.run([str(ROOT / "scripts/lane-stop.sh"), "--scratch",
                                     str(self.scratch), "A"], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("A:build:r1 stopped", result.stdout)
            self.assertEqual(lane_process.verified(json.loads(
                (self.scratch / "lane-processes/A-build-r1.json").read_text())), [])
        finally:
            path = self.scratch / "lane-processes/A-build-r1.json"
            if path.exists():
                for pid in lane_process.verified(json.loads(path.read_text())):
                    try:
                        lane_process.os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            parent.wait(timeout=5)

    def test_descendant_after_leader_exits_is_reported(self):
        parent = self.launch("import subprocess,time; subprocess.Popen(['sleep','30']); time.sleep(.5)")
        data = self.wait_for_members(2)
        parent.wait(timeout=5)
        self.assertTrue(lane_process.verified(data), "AssertionError: descendant was not found")
        path = self.scratch / "lane-processes/A-build-r1.json"
        with patch.object(lane_process.os, "kill") as kill:
            with patch("builtins.print") as output:
                self.assertFalse(lane_process.stop(path, .05))
        self.assertTrue(any("SURVIVED" in call.args[0] for call in output.call_args_list),
                        "AssertionError: live descendant must be reported as SURVIVED")
        self.assertTrue(kill.called)
        for pid in lane_process.verified(data):
            try:
                lane_process.os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def test_all_prints_one_receipt_per_record(self):
        directory = self.scratch / "lane-processes"
        directory.mkdir()
        for name in ("A", "B"):
            (directory / f"{name}-build-r1.json").write_text(json.dumps({
                "id": name, "kind": "build", "round": "1", "pid": 99999999,
                "pgid": 99999999, "members": {"99999999": "old"}}))
        with patch.object(lane_process, "processes", return_value={}):
            with patch("sys.argv", ["lane_process.py", "stop", "--scratch",
                                    str(self.scratch), "--all"]), patch("builtins.print") as output:
                rc = lane_process.main()
        result = type("Result", (), {"returncode": rc,
                                      "stdout": "\n".join(c.args[0] for c in output.call_args_list),
                                      "stderr": ""})()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["A:build:r1 already-gone",
                                                       "B:build:r1 already-gone"])

    def test_changed_start_time_is_not_signalled(self):
        path = self.scratch / "record.json"
        path.write_text(json.dumps({"id": "A", "kind": "build", "round": "1", "pid": 42, "pgid": 42,
                                    "members": {"123": "old"}}))
        with patch.object(lane_process, "processes", return_value={123: (42, "S", "new")}), \
             patch.object(lane_process.os, "kill") as kill, patch("builtins.print") as output:
            self.assertFalse(lane_process.stop(path, .01))
        kill.assert_not_called()
        self.assertEqual(output.call_args.args[0], "A:build:r1 SURVIVED 123")

    def test_recorded_member_outside_group_is_signalled_and_reported(self):
        path = self.scratch / "record.json"
        path.write_text(json.dumps({"id": "A", "kind": "build", "round": "1", "pid": 99999999,
                                    "pgid": 99999999, "members": {"123": "birth"}}))
        with patch.object(lane_process, "processes", return_value={123: (456, "S", "birth")}), \
             patch.object(lane_process.os, "kill") as kill, patch("builtins.print") as output:
            self.assertFalse(lane_process.stop(path, .01))
        self.assertEqual(output.call_args.args[0], "A:build:r1 SURVIVED 123")
        self.assertEqual([call.args[0] for call in kill.call_args_list], [123, 123])

    def test_escaped_child_exit_status(self):
        child = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            current = lane_process.processes(pgid=child.pid, members=[child.pid])
            self.assertIn(child.pid, current)
            path = self.scratch / "lane-processes/A-build-r1.json"
            lane_process.save(path, {"id": "A", "kind": "build", "round": "1",
                                     "pid": 99999999, "pgid": 99999999,
                                     "members": {str(child.pid): current[child.pid][2]}})
            result = subprocess.run([str(ROOT / "scripts/lane-stop.sh"), "--scratch",
                                     str(self.scratch), "A"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("A:build:r1 stopped", result.stdout)
            child.wait(timeout=5)
        finally:
            child.kill()
            child.wait()

    def test_unrecorded_group_member_is_reported_without_signal(self):
        path = self.scratch / "record.json"
        path.write_text(json.dumps({"id": "A", "kind": "build", "round": "1", "pid": 111,
                                    "pgid": 111, "members": {"111": "birth"}}))
        current = {111: (111, "S", "birth"), 222: (111, "S", "late")}
        def terminate(pid, sig):
            current.pop(pid)
        with patch.object(lane_process, "processes", side_effect=lambda **kwargs: current.copy()), \
             patch.object(lane_process.os, "kill", side_effect=terminate) as kill, \
             patch("builtins.print") as output:
            self.assertFalse(lane_process.stop(path, .01))
        self.assertEqual({call.args[0] for call in kill.call_args_list}, {111})
        self.assertEqual(output.call_args.args[0], "A:build:r1 SURVIVED 222")

    def test_unpolled_member_after_leader_becomes_zombie(self):
        data = {"id": "A", "kind": "build", "round": "1", "pid": 111,
                "pgid": 111, "members": {"111": "birth"}}
        group, unrecorded = lane_process.identities(
            data, {111: (111, "Z", "birth"), 222: (111, "S", "late")})
        self.assertEqual(group, [])
        self.assertEqual(unrecorded, {222: "late"})

    def test_reused_group_without_original_leader_is_not_signalled(self):
        path = self.scratch / "record.json"
        path.write_text(json.dumps({"id": "A", "kind": "build", "round": "1", "pid": 111,
                                    "pgid": 111, "members": {"111": "birth"}}))
        with patch.object(lane_process, "processes", return_value={222: (111, "S", "other")}), \
             patch.object(lane_process.os, "kill") as kill, patch("builtins.print") as output:
            self.assertFalse(lane_process.stop(path, .01))
        kill.assert_not_called()
        self.assertEqual(output.call_args.args[0], "A:build:r1 SURVIVED 222")

    def test_late_member_after_leader_terminates_is_reported(self):
        path = self.scratch / "record.json"
        path.write_text(json.dumps({"id": "A", "kind": "build", "round": "1", "pid": 111,
                                    "pgid": 111, "members": {"111": "birth"}}))
        current = {111: (111, "S", "birth")}

        def terminate(pid, sig):
            current.pop(pid)
            current[222] = (111, "S", "late")

        with patch.object(lane_process, "processes", side_effect=lambda **kwargs: current.copy()), \
             patch.object(lane_process.os, "kill", side_effect=terminate) as kill, \
             patch("builtins.print") as output:
            self.assertFalse(lane_process.stop(path, .01))
        self.assertEqual([call.args[0] for call in kill.call_args_list], [111])
        self.assertEqual(output.call_args.args[0], "A:build:r1 SURVIVED 222")

    def snapshot_failure_run(self, polls_before_exit, returncode=0, failures=None, then=None):
        """Drive run() with a leader that exits at the given poll and a snapshot
        that is incomplete from the first scan after the leader was recorded.
        It fails `failures` times (always when None), then returns `then`."""
        state = {"polls": 0, "recorded": False, "failed": 0}

        class Child:
            pid = 111

            def __init__(self):
                self.returncode = None

            def poll(self):
                state["polls"] += 1
                if polls_before_exit is not None and state["polls"] > polls_before_exit:
                    self.returncode = returncode
                    return returncode
                return None

            def wait(self):
                return self.returncode

        def snapshot(**kwargs):
            if state["recorded"]:
                if failures is None or state["failed"] < failures:
                    state["failed"] += 1
                    raise OSError("incomplete process snapshot at pid 111")
                return then
            state["recorded"] = True
            return {111: (111, "S", "leader")}

        args = argparse.Namespace(output=str(self.scratch / "output"), command=["stub"],
                                  scratch=str(self.scratch), id="A", kind="build", round="1")
        with patch.object(lane_process.subprocess, "Popen", return_value=Child()), \
             patch.object(lane_process, "processes", side_effect=snapshot), \
             patch.object(lane_process.os, "write", return_value=1):
            return lane_process.run(args)

    def test_incomplete_snapshot_after_leader_exit_keeps_exit_status(self):
        # poll 1 is the recording loop; poll 2 is the final loop and sees the exit.
        self.assertEqual(self.snapshot_failure_run(1, returncode=3), 3,
                         "AssertionError: exit status lost to an incomplete snapshot")

    def test_incomplete_snapshot_after_leader_exit_finalises_record(self):
        self.snapshot_failure_run(1)
        data = json.loads((self.scratch / "lane-processes/A-build-r1.json").read_text())
        self.assertEqual(data["finalised"], {"returncode": 0, "snapshot": "incomplete"},
                         "AssertionError: record must say the lane exited")
        self.assertEqual(data["members"], {"111": "leader"})

    def unverified_cli(self):
        return subprocess.run([sys.executable, str(ROOT / "scripts/lane_process.py"),
                               "unverified", "--scratch", str(self.scratch), "--id", "A",
                               "--kind", "build", "--round", "1"]).returncode

    def test_transient_snapshot_failure_after_exit_records_live_descendant(self):
        # The first scan after the exit fails, the retry succeeds and sees a
        # descendant that was spawned since the last good scan.
        after = {111: (111, "Z", "leader"), 222: (111, "S", "descendant")}
        self.assertEqual(self.snapshot_failure_run(1, returncode=3, failures=1, then=after), 3)
        data = json.loads((self.scratch / "lane-processes/A-build-r1.json").read_text())
        self.assertEqual(data["members"], {"111": "leader", "222": "descendant"},
                         "AssertionError: live descendant was not recorded after a retry")
        self.assertNotIn("finalised", data, "AssertionError: a cleared failure must not finalise")
        self.assertEqual(self.unverified_cli(), lane_process.UNVERIFIED_CLEAN)

    def test_every_retry_failing_finalises_and_flags_unverified_descendants(self):
        self.assertEqual(self.snapshot_failure_run(1, returncode=3), 3,
                         "AssertionError: true exit status lost")
        path = self.scratch / "lane-processes/A-build-r1.json"
        data = json.loads(path.read_text())
        self.assertEqual(data["finalised"], {"returncode": 3, "snapshot": "incomplete"})
        self.assertEqual(lane_process.unverified(path), lane_process.UNVERIFIED_FLAGGED,
                         "AssertionError: record not flagged")
        self.assertEqual(self.unverified_cli(), lane_process.UNVERIFIED_FLAGGED)
        envelope = lane_result.build_result(
            raw_path=ROOT / "scripts/tests/fixtures/lane-result-completed.jsonl",
            result_path=self.scratch / "run.json", output_path=self.scratch / "run.output.md",
            requested_model="m", exit_status=3, handback_path=self.scratch / "none",
            descendants_unverified=lane_process.unverified(path) != lane_process.UNVERIFIED_CLEAN)
        self.assertIs(envelope.get("descendants_unverified"), True,
                      "AssertionError: result does not say descendants are unverified")
        self.assertEqual(json.loads((self.scratch / "run.json").read_text())["exit_status"], 3)
        clean = lane_result.build_result(
            raw_path=ROOT / "scripts/tests/fixtures/lane-result-completed.jsonl",
            result_path=self.scratch / "clean.json", output_path=self.scratch / "clean.output.md",
            requested_model="m", exit_status=0, handback_path=self.scratch / "none")
        self.assertNotIn("descendants_unverified", clean)

    @staticmethod
    def identity(**overrides):
        record = {"id": "A", "kind": "build", "round": "1", "pid": 111, "pgid": 111,
                  "members": {"111": "leader"}}
        record.update(overrides)
        return record

    def unverified_record(self, text, mode=None):
        directory = self.scratch / "lane-processes"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "A-build-r1.json"
        if text is not None:
            path.write_text(text)
            if mode is not None:
                path.chmod(mode)
                self.addCleanup(path.chmod, 0o600)
        return path

    def test_unverified_statuses_are_distinct_and_avoid_argparse_exit(self):
        statuses = {lane_process.UNVERIFIED_CLEAN, lane_process.UNVERIFIED_FLAGGED,
                    lane_process.UNVERIFIED_UNREADABLE}
        self.assertEqual(len(statuses), 3, "AssertionError: statuses collide")
        self.assertNotIn(2, statuses, "AssertionError: status collides with argparse")

    def test_unverified_missing_record_is_unreadable(self):
        path = self.unverified_record(None)
        self.assertEqual(lane_process.unverified(path), lane_process.UNVERIFIED_UNREADABLE,
                         "AssertionError: missing record not reported unreadable")
        self.assertEqual(self.unverified_cli(), lane_process.UNVERIFIED_UNREADABLE)

    def test_unverified_malformed_record_is_unreadable(self):
        for text in ("{not json", "[]", "null", "",
                     "{}",
                     json.dumps({"members": {}}),
                     json.dumps(self.identity(finalised="incomplete")),
                     json.dumps(self.identity(finalised=[1])),
                     json.dumps(self.identity(finalised=None)),
                     json.dumps(self.identity(finalised={})),
                     json.dumps(self.identity(finalised={"snapshot": 5})),
                     json.dumps(self.identity(finalised={"snapshot": "INCOMPLETE"})),
                     json.dumps(self.identity(pgid="7")),
                     json.dumps(self.identity(members={})),
                     json.dumps(self.identity(members=[1]))):
            path = self.unverified_record(text)
            self.assertEqual(lane_process.unverified(path), lane_process.UNVERIFIED_UNREADABLE,
                             f"AssertionError: malformed record {text!r} not reported unreadable")
        self.assertEqual(self.unverified_cli(), lane_process.UNVERIFIED_UNREADABLE)

    def test_unverified_unreadable_file_is_unreadable(self):
        path = self.unverified_record(json.dumps(self.identity()), mode=0)
        self.assertEqual(lane_process.unverified(path), lane_process.UNVERIFIED_UNREADABLE,
                         "AssertionError: unreadable file not reported unreadable")
        self.assertEqual(self.unverified_cli(), lane_process.UNVERIFIED_UNREADABLE)

    def test_unverified_clean_record_is_clean(self):
        path = self.unverified_record(json.dumps(self.identity()))
        self.assertEqual(lane_process.unverified(path), lane_process.UNVERIFIED_CLEAN,
                         "AssertionError: clean record not reported clean")
        self.assertEqual(self.unverified_cli(), lane_process.UNVERIFIED_CLEAN)
        path = self.unverified_record(json.dumps(self.identity(
            finalised={"returncode": 0, "snapshot": "complete"})))
        self.assertEqual(lane_process.unverified(path), lane_process.UNVERIFIED_CLEAN)

    def test_unverified_finalised_incomplete_record_is_flagged(self):
        path = self.unverified_record(json.dumps(self.identity(
            finalised={"returncode": 3, "snapshot": "incomplete"})))
        self.assertEqual(lane_process.unverified(path), lane_process.UNVERIFIED_FLAGGED,
                         "AssertionError: finalised-incomplete record not flagged")
        self.assertEqual(self.unverified_cli(), lane_process.UNVERIFIED_FLAGGED)

    def test_incomplete_snapshot_while_leader_runs_stays_fail_closed(self):
        with patch.object(lane_process.os, "killpg"), \
             self.assertRaisesRegex(OSError, "incomplete process snapshot"):
            self.snapshot_failure_run(None)
        data = json.loads((self.scratch / "lane-processes/A-build-r1.json").read_text())
        self.assertNotIn("finalised", data, "AssertionError: running lane must not be finalised")

    class FakeProc:
        """A stand-in for libproc: `pids` are listed; `reads[pid]` is the list of
        pgids (or None for a short read) that successive proc_pidinfo calls give."""

        def __init__(self, pids, reads):
            self.reads = {pid: list(values) for pid, values in reads.items()}
            self.calls = {pid: 0 for pid in reads}

            # Plain functions, so the code under test can set argtypes on them.
            def proc_listpids(kind, arg, buffer, size):
                if buffer is None:
                    return 4 * len(pids)
                for index, pid in enumerate(pids):
                    buffer[index] = pid
                return 4 * len(pids)

            def proc_pidinfo(pid, flavor, arg, reference, size):
                self.calls[pid] += 1
                value = self.reads[pid].pop(0)
                if value is None:
                    return 0
                reference._obj.pid = pid
                reference._obj.pgid = value
                return size

            self.proc_listpids = proc_listpids
            self.proc_pidinfo = proc_pidinfo

    def mac_snapshot(self, lib, gone=()):
        """processes() on the macOS branch against `lib`; a pid in `gone` exists
        for the first existence check and not after."""
        seen = {}

        def getpgid(pid):
            seen[pid] = seen.get(pid, 0) + 1
            if pid in gone and seen[pid] > 1:
                raise ProcessLookupError(pid)
            return 111

        with patch.object(lane_process.sys, "platform", "darwin"), \
             patch.object(lane_process.ctypes, "CDLL", return_value=lib), \
             patch.object(lane_process.os, "getpgid", side_effect=getpgid):
            return lane_process.processes(pgid=111, members=())

    def test_vanished_pid_is_skipped_and_other_rows_returned(self):
        lib = self.FakeProc([111, 222], {111: [111], 222: [None, None]})
        rows = self.mac_snapshot(lib, gone={222})
        self.assertEqual(set(rows), {111},
                         "AssertionError: a pid that exited mid-scan must be skipped, not fatal")
        self.assertEqual(lib.calls[222], 1, "AssertionError: a vanished pid must not be retried")

    def test_live_pid_with_one_short_read_is_read_again(self):
        lib = self.FakeProc([111, 222], {111: [111], 222: [None, 111]})
        rows = self.mac_snapshot(lib)
        self.assertEqual(set(rows), {111, 222},
                         "AssertionError: a live pid must be retried once, not dropped")
        self.assertEqual(lib.calls[222], 2)

    def test_live_pid_short_twice_fails_by_name(self):
        lib = self.FakeProc([111, 222], {111: [111], 222: [None, None, None]})
        with self.assertRaisesRegex(OSError, "incomplete process snapshot at pid 222"):
            self.mac_snapshot(lib)
        self.assertEqual(lib.calls[222], 2,
                         "AssertionError: a live pid is retried once, no more")

    def failing_watcher_run(self, descendant, kill_group=True):
        """Run the real watcher on a real lane whose first scan after the leader
        was recorded fails once. Returns (leader pid, descendant pid or None)."""
        marker = self.scratch / "descendant.pid"
        program = "import time; time.sleep(30)"
        if descendant:
            program = ("import os, subprocess, time\n"
                       "p = subprocess.Popen(['sleep', '60'])\n"
                       f"open({str(marker) + '.tmp'!r}, 'w').write(str(p.pid))\n"
                       f"os.replace({str(marker) + '.tmp'!r}, {str(marker)!r})\n"
                       "time.sleep(60)\n")
        real = lane_process.processes
        state = {"failed": False}

        def flaky(*args, **kwargs):
            if kwargs.get("members") and not state["failed"]:
                state["failed"] = True
                if descendant:
                    until = time.monotonic() + 10
                    while not marker.exists() and time.monotonic() < until:
                        time.sleep(0.01)
                raise OSError("incomplete process snapshot at pid 1")
            return real(*args, **kwargs)

        args = argparse.Namespace(output=str(self.scratch / "output"),
                                  command=[sys.executable, "-c", program],
                                  scratch=str(self.scratch), id="A", kind="build", round="1")
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(lane_process, "processes", side_effect=flaky))
            if not kill_group:
                stack.enter_context(patch.object(lane_process.os, "killpg"))
            began = time.monotonic()
            with self.assertRaisesRegex(OSError, "incomplete process snapshot"):
                lane_process.run(args)
            self.elapsed = time.monotonic() - began
        record = json.loads((self.scratch / "lane-processes/A-build-r1.json").read_text())
        grandchild = int(marker.read_text()) if descendant and marker.exists() else None
        return record["pid"], grandchild

    def alive(self, pid):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            time.sleep(0.05)
        return True

    def assert_identity_free(self):
        path = self.scratch / "lane-processes/A-build-r1.json"
        try:
            lane_process.save(path, {"id": "A", "kind": "build", "round": "1",
                                     "pid": 99999999, "pgid": 99999999,
                                     "members": {"99999999": "next"}})
        except FileExistsError as error:
            self.fail(f"AssertionError: identity still active after watcher failure: {error}")

    def test_watcher_failure_kills_process_group_and_frees_identity(self):
        leader, grandchild = self.failing_watcher_run(descendant=True)
        try:
            self.assertFalse(self.alive(leader), "AssertionError: lane leader survived the watcher failure")
            self.assertIsNotNone(grandchild, "fixture did not start a descendant")
            self.assertFalse(self.alive(grandchild),
                             "AssertionError: unrecorded descendant survived the watcher failure")
            self.assert_identity_free()
        finally:
            for pid in (leader, grandchild):
                if pid is not None:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def test_save_failure_after_leader_exit_still_kills_unrecorded_descendant(self):
        # The leader exits, the watcher observes it, then save() fails. A
        # descendant started after the last good save is not in the record, so
        # only a kill of the original group can stop it.
        go = self.scratch / "go"
        marker = self.scratch / "descendant.pid"
        program = ("import os, subprocess, time\n"
                   f"go = {str(go)!r}\n"
                   "while not os.path.exists(go):\n"
                   "    time.sleep(0.01)\n"
                   "p = subprocess.Popen(['sleep', '60'])\n"
                   f"open({str(marker) + '.tmp'!r}, 'w').write(str(p.pid))\n"
                   f"os.replace({str(marker) + '.tmp'!r}, {str(marker)!r})\n")
        record_path = self.scratch / "lane-processes/A-build-r1.json"
        real_save = lane_process.save
        state = {"calls": 0}

        def leader_exited():
            leader = json.loads(record_path.read_text())["pid"]
            info = os.waitid(os.P_PID, leader, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            return info is not None

        def flaky_save(target, data):
            state["calls"] += 1
            if state["calls"] <= 2:
                real_save(target, data)
                if state["calls"] == 2:
                    # Last good save is on disk: now let the leader spawn its
                    # descendant and exit, and wait until both have happened.
                    go.write_text("1")
                    until = time.monotonic() + 10
                    while time.monotonic() < until and not (marker.exists() and leader_exited()):
                        time.sleep(0.01)
                return
            raise OSError("write failed")

        args = argparse.Namespace(output=str(self.scratch / "output"),
                                  command=[sys.executable, "-c", program],
                                  scratch=str(self.scratch), id="A", kind="build", round="1")
        grandchild = None
        try:
            with patch.object(lane_process, "save", side_effect=flaky_save):
                with self.assertRaisesRegex(OSError, "write failed"):
                    lane_process.run(args)
            grandchild = int(marker.read_text()) if marker.exists() else None
            self.assertIsNotNone(grandchild, "fixture did not start a descendant")
            self.assertNotIn(str(grandchild), json.loads(record_path.read_text())["members"],
                             "fixture: the descendant must be absent from the record")
            self.assertFalse(self.alive(grandchild),
                             "AssertionError: descendant survived cleanup after the leader was reaped")
            self.assert_identity_free()
        finally:
            if grandchild is not None:
                try:
                    os.kill(grandchild, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_watcher_failure_releases_recorded_identity_through_stop(self):
        # With the group kill neutralised, stop() alone must free the identity.
        leader, _ = self.failing_watcher_run(descendant=False, kill_group=False)
        try:
            self.assertLess(self.elapsed, 15, "AssertionError: failure cleanup waited for the lane to exit by itself")
            self.assertFalse(self.alive(leader),
                             "AssertionError: recorded leader survived the watcher failure")
            self.assert_identity_free()
        finally:
            try:
                os.kill(leader, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def test_leader_exit_between_poll_and_snapshot_is_exit(self):
        # poll 1 recording, poll 2 final loop (running), poll 3 recheck after the failure.
        self.assertEqual(self.snapshot_failure_run(2), 0,
                         "AssertionError: exit during the scan must not read as running")

    def test_failed_first_record_does_not_release_command(self):
        marker = self.scratch / "executed"
        args = argparse.Namespace(output=str(self.scratch / "output"),
                                  command=[sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"],
                                  scratch=str(self.scratch), id="A", kind="build", round="1")
        with patch.object(lane_process, "save", side_effect=OSError("write failed")):
            with self.assertRaisesRegex(OSError, "write failed"):
                lane_process.run(args)
        self.assertFalse(marker.exists(), "command ran without a stop record")

    def test_gated_child_ignores_hostile_pythonpath(self):
        shadow = self.scratch / "shadow"
        shadow.mkdir()
        (shadow / "json.py").write_text('raise RuntimeError("HIJACKED-JSON")\n')
        marker = self.scratch / "executed"
        output = self.scratch / "output"
        result = subprocess.run(
            [sys.executable, "-I", str(ROOT / "scripts/lane_process.py"), "run",
             "--scratch", str(self.scratch), "--id", "A", "--kind", "build",
             "--round", "1", "--output", str(output), "--", sys.executable,
             "-c", f"open({str(marker)!r}, 'w').close()"],
            env={**os.environ, "PYTHONPATH": str(shadow)}, capture_output=True,
            text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr + output.read_text())
        self.assertTrue(marker.exists(), "gated command did not run")

    def test_second_active_launch_cannot_replace_identity(self):
        first = self.launch("import time; time.sleep(30)")
        path = self.scratch / "lane-processes/A-build-r1.json"
        original = None
        try:
            original = self.wait_for_members(1)
            marker = self.scratch / "second-executed"
            second = subprocess.run(
                [sys.executable, str(ROOT / "scripts/lane_process.py"), "run",
                 "--scratch", str(self.scratch), "--id", "A", "--kind", "build",
                 "--round", "1", "--output", str(self.scratch / "second-output"),
                 "--", sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"],
                capture_output=True, text=True, timeout=5)
            self.assertNotEqual(second.returncode, 0,
                                "AssertionError: duplicate active launch must fail")
            self.assertIn("identity already active", second.stderr)
            self.assertFalse(marker.exists(), "duplicate command escaped its gate")
            self.assertEqual(json.loads(path.read_text())["pid"], original["pid"],
                             "AssertionError: active identity was overwritten")
            self.assertIsNone(first.poll(), "original process was stopped")
        finally:
            subprocess.run([str(ROOT / "scripts/lane-stop.sh"), "--scratch",
                            str(self.scratch), "A"], capture_output=True, timeout=10)
            if original is not None:
                for pid in lane_process.verified(original):
                    os.kill(pid, signal.SIGKILL)
            first.wait(timeout=5)

    def test_short_mac_pidinfo_scan_is_unverified(self):
        path = self.scratch / "lane-processes/A-build-r1.json"
        lane_process.save(path, {"id": "A", "kind": "build", "round": "1",
                                 "pid": 111, "pgid": 111, "members": {"111": "birth"}})

        class Call:
            def __init__(self, values):
                self.values = iter(values)

            def __call__(self, *args):
                return next(self.values)

        def list_pids(*args):
            if args[2] is None:
                return 4
            args[2][0] = 111
            return 4

        lib = type("Lib", (), {"proc_listpids": Call([]),
                               "proc_pidinfo": Call([0, 0])})()
        lib.proc_listpids = list_pids
        with patch.object(lane_process.sys, "platform", "darwin"), \
             patch.object(lane_process.ctypes, "CDLL", return_value=lib), \
             patch("sys.argv", ["lane_process.py", "stop", "--scratch",
                                str(self.scratch), "A"]), \
             patch("builtins.print") as output, \
             patch.object(lane_process.os, "getpgid", return_value=111), \
             patch.object(lane_process.os, "kill") as kill:
            rc = lane_process.main()
        self.assertEqual(rc, 1, "AssertionError: incomplete scan must fail closed")
        self.assertEqual(output.call_args_list[0].args[0], "A:build:r1 unverified",
                         "AssertionError: short pidinfo must not claim process death")
        kill.assert_not_called()

    def test_failed_process_list_never_claims_gone(self):
        path = self.scratch / "lane-processes/A-build-r1.json"
        lane_process.save(path, {"id": "A", "kind": "build", "round": "1",
                                 "pid": 111, "pgid": 111, "members": {"111": "birth"}})

        class Call:
            def __init__(self, values):
                self.values = iter(values)

            def __call__(self, *args):
                return next(self.values)

        for values in ([-1, 4], [4, -1]):
            with self.subTest(values=values):
                lib = type("Lib", (), {"proc_listpids": Call(values),
                                        "proc_pidinfo": Call([])})()
                with patch.object(lane_process.sys, "platform", "darwin"), \
                     patch.object(lane_process.ctypes, "CDLL", return_value=lib), \
                     patch("sys.argv", ["lane_process.py", "stop", "--scratch",
                                        str(self.scratch), "A"]), \
                     patch("builtins.print") as output:
                    rc = lane_process.main()
                self.assertEqual(rc, 1)
                self.assertEqual(output.call_args_list[0].args[0], "A:build:r1 unverified",
                                 "failed process list claimed the process was gone")

    def test_immediate_leader_exit_records_surviving_descendant(self):
        parent = self.launch("import subprocess; subprocess.Popen(['sleep','30'])")
        try:
            parent.wait(timeout=5)
            data = self.wait_for_members(2)
            self.assertTrue(lane_process.verified(data),
                            "AssertionError: descendant must be recorded after leader exit")
            path = self.scratch / "lane-processes/A-build-r1.json"
            with patch.object(lane_process.os, "kill") as kill, \
                 patch("builtins.print") as output:
                self.assertFalse(lane_process.stop(path, .01))
            self.assertTrue(kill.called)
            self.assertIn("SURVIVED", output.call_args.args[0])
        finally:
            path = self.scratch / "lane-processes/A-build-r1.json"
            if path.exists():
                for pid in lane_process.verified(json.loads(path.read_text())):
                    try:
                        lane_process.os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def test_final_scan_follows_observed_leader_exit(self):
        exited = False
        polls = 0
        class Child:
            pid = 111
            returncode = 0

            def poll(self):
                nonlocal exited, polls
                polls += 1
                if polls == 1:
                    return None
                exited = True
                return 0

        def snapshot(**kwargs):
            return {222: (111, "S", "child")} if exited else {111: (111, "S", "leader")}

        args = argparse.Namespace(output=str(self.scratch / "output"), command=["stub"],
                                  scratch=str(self.scratch), id="A", kind="build", round="1")
        with patch.object(lane_process.subprocess, "Popen", return_value=Child()), \
             patch.object(lane_process, "processes", side_effect=snapshot), \
             patch.object(lane_process.os, "write", return_value=1):
            self.assertEqual(lane_process.run(args), 0)
        data = json.loads((self.scratch / "lane-processes/A-build-r1.json").read_text())
        self.assertEqual(data["members"], {"111": "leader", "222": "child"},
                         "AssertionError: final scan must record child after leader exit")

    def test_empty_identity_record_is_corrupt(self):
        path = self.scratch / "record.json"
        path.write_text(json.dumps({"id": "A", "kind": "build", "round": "1", "pid": 111,
                                    "pgid": 111, "members": {}}))
        with self.assertRaisesRegex(ValueError, "invalid identity"):
            lane_process.read_record(path)

    def test_corrupt_record_does_not_abort_other_stops(self):
        directory = self.scratch / "lane-processes"
        directory.mkdir()
        (directory / "A.json").write_text("{")
        (directory / "C.json").write_text('{"id":"C"}')
        (directory / "B.json").write_text(json.dumps({"id": "B", "kind": "build",
            "round": "1", "pid": 99999999, "pgid": 99999999,
            "members": {"99999999": "old"}}))
        result = subprocess.run([str(ROOT / "scripts/lane-stop.sh"), "--scratch",
                                 str(self.scratch), "--all"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("A.json CORRUPT", result.stdout)
        self.assertIn("C.json CORRUPT", result.stdout)
        self.assertIn("B:build:r1 already-gone", result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        single = subprocess.run([str(ROOT / "scripts/lane-stop.sh"), "--scratch",
                                 str(self.scratch), "B"], capture_output=True, text=True)
        self.assertEqual(single.returncode, 1, single.stdout + single.stderr)
        self.assertIn("A.json CORRUPT", single.stdout)
        self.assertIn("B:build:r1 already-gone", single.stdout)

    def test_linux_processes_from_fixture_root(self):
        proc = self.scratch / "proc"
        (proc / "123").mkdir(parents=True)
        fields = ["S", "1", "456", "456"] + ["0"] * 15 + ["777"]
        (proc / "123/stat").write_text("123 (task with spaces) " + " ".join(fields))
        with patch.object(lane_process.sys, "platform", "linux"):
            self.assertEqual(lane_process.processes(proc), {123: (456, "S", "777")})

    def test_unreadable_recorded_linux_stat_reports_survivor(self):
        directory = self.scratch / "lane-processes"
        directory.mkdir()
        (directory / "A-build-r1.json").write_text(json.dumps({
            "id": "A", "kind": "build", "round": "1", "pid": 123,
            "pgid": 123, "members": {"123": "birth"}}))
        proc = self.scratch / "proc"
        (proc / "123").mkdir(parents=True)
        real_processes = lane_process.processes
        real_read_text = Path.read_text

        def read_text(path, *args, **kwargs):
            if path == proc / "123/stat":
                raise PermissionError("stat denied")
            return real_read_text(path, *args, **kwargs)

        with patch.object(lane_process.sys, "platform", "linux"), \
             patch.object(lane_process, "processes",
                          side_effect=lambda **kwargs: real_processes(proc, **kwargs)), \
             patch.object(Path, "read_text", read_text), \
             patch("sys.argv", ["lane_process.py", "stop", "--scratch",
                                str(self.scratch), "A"]), \
             patch("builtins.print") as output, \
             patch.object(lane_process.os, "kill") as kill:
            rc = lane_process.main()
        self.assertEqual(rc, 1, "unreadable recorded PID must fail verification")
        self.assertEqual(output.call_args.args[0], "A:build:r1 SURVIVED 123")
        kill.assert_not_called()

    def test_malformed_recorded_linux_stat_reports_survivor(self):
        pid = os.getpid()
        directory = self.scratch / "lane-processes"
        directory.mkdir()
        (directory / "A-build-r1.json").write_text(json.dumps({
            "id": "A", "kind": "build", "round": "1", "pid": pid,
            "pgid": pid, "members": {str(pid): "birth"}}))
        proc = self.scratch / "proc"
        (proc / str(pid)).mkdir(parents=True)
        real_processes = lane_process.processes
        for stat in (f"{pid} (task S 1 2", f"{pid} (task) S 1",
                     f"{pid} (task) S 1 invalid " + "0 " * 17 + "birth",
                     f"{pid} (task) S 1 2 " + "0 " * 16 + "invalid"):
            with self.subTest(stat=stat):
                (proc / str(pid) / "stat").write_text(stat)
                with patch.object(lane_process.sys, "platform", "linux"), \
                     patch.object(lane_process, "processes",
                                  side_effect=lambda **kwargs: real_processes(proc, **kwargs)), \
                     patch("sys.argv", ["lane_process.py", "stop", "--scratch",
                                        str(self.scratch), "A"]), \
                     patch("builtins.print") as output, \
                     patch.object(lane_process.os, "kill") as kill:
                    rc = lane_process.main()
                self.assertEqual(rc, 1, "malformed stat for a live recorded PID must fail verification")
                self.assertEqual(output.call_args.args[0], f"A:build:r1 SURVIVED {pid}")
                kill.assert_not_called()


class PidReuseTests(unittest.TestCase):
    """A recorded lane member whose pid the system has given to another process.
    Both reads are faked at the module's real call boundaries: the libproc
    object processes() loads (proc_listpids, proc_pidinfo) and the module-level
    kernel_start_time() it calls for the kernel process table."""

    class FakeProc:
        """`listed` are the pids proc_listpids gives for the group; `reads[pid]`
        is the list of (pgid, start_sec, start_usec), or None for a short read,
        that successive proc_pidinfo calls give."""

        def __init__(self, listed, reads):
            self.reads = {pid: list(values) for pid, values in reads.items()}

            def proc_listpids(kind, arg, buffer, size):
                if buffer is None:
                    return 4 * len(listed)
                for index, pid in enumerate(listed):
                    buffer[index] = pid
                return 4 * len(listed)

            def proc_pidinfo(pid, flavor, arg, reference, size):
                value = self.reads[pid].pop(0)
                if value is None:
                    return 0
                reference._obj.pid = pid
                reference._obj.pgid, reference._obj.start_sec, reference._obj.start_usec = value
                return size

            self.proc_listpids = proc_listpids
            self.proc_pidinfo = proc_pidinfo

    def snapshot(self, lib, members, kernel):
        """processes() on the macOS branch for group 111; every pid exists, and
        kernel_start_time() answers from `kernel` (pid -> string or None)."""
        asked = []

        def kernel_start_time(pid):
            asked.append(pid)
            return kernel.get(pid)

        with patch.object(lane_process.sys, "platform", "darwin"), \
             patch.object(lane_process.ctypes, "CDLL", return_value=lib), \
             patch.object(lane_process.os, "getpgid", return_value=999), \
             patch.object(lane_process, "kernel_start_time", side_effect=kernel_start_time):
            return lane_process.processes(pgid=111, members=members), asked

    def test_a_recorded_pid_with_a_different_full_read_start_is_skipped(self):
        lib = self.FakeProc([111], {111: [(111, 5, 0)], 222: [(999, 9, 1)]})
        rows, _ = self.snapshot(lib, {"111": "5.0", "222": "7.0"}, {})
        self.assertEqual(set(rows), {111},
                         "AssertionError: a recorded pid now started at a different time is not ours")

    def test_b_short_read_with_a_different_kernel_start_is_skipped(self):
        lib = self.FakeProc([111], {111: [(111, 5, 0)], 222: [None, None]})
        rows, asked = self.snapshot(lib, {"111": "5.0", "222": "7.0"}, {222: "9.1"})
        self.assertEqual(set(rows), {111},
                         "AssertionError: a kernel start time that differs proves the pid was reused")
        self.assertEqual(asked, [222])

    def test_c_short_read_with_no_readable_start_stays_fatal(self):
        lib = self.FakeProc([111], {111: [(111, 5, 0)], 222: [None, None]})
        with self.assertRaisesRegex(OSError, "incomplete process snapshot at pid 222"):
            self.snapshot(lib, {"111": "5.0", "222": "7.0"}, {222: None})

    def test_d_live_member_with_a_matching_full_read_start_is_kept(self):
        lib = self.FakeProc([111], {111: [(111, 5, 0)], 222: [(999, 7, 0)]})
        rows, asked = self.snapshot(lib, {"111": "5.0", "222": "7.0"}, {})
        self.assertEqual(rows.get(222), (999, "S", "7.0"),
                         "AssertionError: a recorded member with its own start time must be kept")
        self.assertEqual(asked, [], "AssertionError: a full read needs no kernel read")

    def test_d_live_member_short_read_with_a_matching_kernel_start_stays_fatal(self):
        # The process is still ours but its group and state cannot be read, so
        # the snapshot stays incomplete: stop() reports it unverified.
        lib = self.FakeProc([111], {111: [(111, 5, 0)], 222: [None, None]})
        with self.assertRaisesRegex(OSError, "incomplete process snapshot at pid 222"):
            self.snapshot(lib, {"111": "5.0", "222": "7.0"}, {222: "7.0"})

    def test_e_unrecorded_group_pid_with_a_short_read_stays_fatal(self):
        lib = self.FakeProc([111, 333], {111: [(111, 5, 0)], 333: [None, None]})
        with self.assertRaisesRegex(OSError, "incomplete process snapshot at pid 333"):
            self.snapshot(lib, {"111": "5.0"}, {333: "9.1"})

    def test_recorded_pid_still_in_the_group_is_never_skipped(self):
        # A pid listed in the lane's own group belongs to the lane whatever its
        # start time; dropping it would hide a lane process from stop().
        lib = self.FakeProc([111, 222], {111: [(111, 5, 0)], 222: [(111, 9, 1)]})
        rows, _ = self.snapshot(lib, {"111": "5.0", "222": "7.0"}, {})
        self.assertEqual(rows.get(222), (111, "S", "9.1"),
                         "AssertionError: a group process must stay in the snapshot")
        lib = self.FakeProc([111, 222], {111: [(111, 5, 0)], 222: [None, None]})
        with self.assertRaisesRegex(OSError, "incomplete process snapshot at pid 222"):
            self.snapshot(lib, {"111": "5.0", "222": "7.0"}, {222: "9.1"})

    def stop_cli(self, kernel):
        """lane_process stop for a lane whose only member, 111, has gone from
        its group while pid 111 now reads short."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        scratch = Path(temp.name)
        lane_process.save(scratch / "lane-processes/A-build-r1.json",
                          {"id": "A", "kind": "build", "round": "1",
                           "pid": 111, "pgid": 111, "members": {"111": "5.0"}})
        lib = self.FakeProc([], {111: [None] * 20})
        with patch.object(lane_process.sys, "platform", "darwin"), \
             patch.object(lane_process.ctypes, "CDLL", return_value=lib), \
             patch.object(lane_process.os, "getpgid", return_value=999), \
             patch.object(lane_process, "kernel_start_time", return_value=kernel), \
             patch("sys.argv", ["lane_process.py", "stop", "--scratch", str(scratch), "A"]), \
             patch("builtins.print") as output, \
             patch.object(lane_process.os, "kill") as kill:
            rc = lane_process.main()
        kill.assert_not_called()
        return rc, output.call_args_list[0].args[0]

    def test_stop_reports_gone_only_when_reuse_is_proven(self):
        self.assertEqual(self.stop_cli("9.1"), (0, "A:build:r1 already-gone"),
                         "AssertionError: a pid reused by another process is not the lane")
        for kernel in (None, "5.0"):
            with self.subTest(kernel=kernel):
                self.assertEqual(self.stop_cli(kernel), (1, "A:build:r1 unverified"),
                                 "AssertionError: an unproven short read must not claim the lane gone")


if __name__ == "__main__":
    unittest.main()
