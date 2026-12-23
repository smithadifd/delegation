#!/usr/bin/env python3
"""Run one command under a shared monotonic deadline.

Usage:
  bounded-run.py <deadline> -- <command> [args...]
  bounded-run.py --deadline-in <seconds>
  bounded-run.py --remaining <deadline>

<deadline> is a time.monotonic() value. The monotonic clock is shared by every
process on the host, so one deadline bounds a series of separate commands.

The command runs in its own session (its process group id is its pid) with
inherited stdio. The runner polls the command with a non-blocking waitpid; it
never blocks on it.

Killing: when the deadline passes, or the runner gets SIGTERM, SIGINT or SIGHUP,
the runner sends SIGKILL to the command's whole process group (and to the
command itself when the group kill is refused), reaps the command, and then
probes the group with killpg(pgid, 0), re-sending SIGKILL on each tick, for a
fixed grace of GRACE_SECONDS. Only ESRCH from that probe, after the command is
reaped, proves the group empty. The command's own exit state is never taken as
proof that its group is gone. There is no SIGTERM escalation: SIGKILL only.

Exit statuses:
  the command's own status   the command exited on its own; any processes it
                             left behind are left alone
  128 + n                    the command was killed by signal n
  124                        the deadline had already passed (the command was
                             never started), or the deadline passed, the
                             runner killed the group and proved it empty
  125                        the runner had to kill the group and could not
                             prove it empty within the grace; the runner
                             prints one stderr line beginning
                             "bounded-run: kill unproven"
  127                        the command could not be started
  2                          usage error
A command can itself exit 124, 125, 127 or 2, so callers must not infer the
cause from the status alone: a runner-generated 125 is the only 125 that comes
with the "bounded-run: kill unproven" stderr line, and every caller must read
125 as failure.

Stop signals: SIGTERM, SIGINT and SIGHUP are recorded by a handler that does
nothing else; a signal already ignored when the runner starts stays ignored.
After a recorded stop signal the runner kills the group as above, prints the
unproven line when the group was not proven empty, then restores the default
handler and re-raises the signal so the runner dies by it (a calling shell sees
the same signal death a Ctrl-C would give it). A stop signal that arrives after
the command has already exited, and been reaped, does not change the result:
the runner returns the command's status. A stop signal that arrives while the
runner is killing the group on the deadline is not lost: after the kill (and
the unproven line, when unproven) the runner dies by that signal. The runner
returns, or dies by the signal, within the deadline (or the signal) plus the
grace.

Out of scope: descendants that call setsid or setpgid to leave the group; an
unkillable command that still holds the caller's captured stdout; sweeping the
group when the command exits on its own; pgid reuse after a group empties.

--deadline-in prints the deadline <seconds> from now. --remaining prints the
whole seconds left (rounded up), or exits 124 when none are left.
"""

from __future__ import annotations

import math
import os
import signal
import subprocess
import sys
import time

TIMED_OUT = 124
KILL_UNPROVEN = 125
SPAWN_FAILED = 127
GRACE_SECONDS = 2.0
TICK_SECONDS = 0.02
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

# The first stop signal received; the handler only records it.
stop_received: list[int] = []


def parse_deadline(value: str) -> float:
    try:
        deadline = float(value)
    except ValueError:
        raise SystemExit(2)
    if not math.isfinite(deadline):
        raise SystemExit(2)
    return deadline


def record_stop_signal(signum: int, frame: object) -> None:
    if not stop_received:
        stop_received.append(signum)


def install_stop_handlers() -> None:
    for signum in STOP_SIGNALS:
        if signal.getsignal(signum) == signal.SIG_IGN:
            continue
        signal.signal(signum, record_stop_signal)


def exit_status(status: int) -> int:
    # waitpid runs without WUNTRACED or WCONTINUED, so a reaped status is
    # either an exit or a death by signal.
    if os.WIFSIGNALED(status):
        return 128 + os.WTERMSIG(status)
    return os.WEXITSTATUS(status)


def try_reap(pid: int) -> int | None:
    """The command's raw wait status once it is reaped, else None. Never blocks.

    ECHILD (the pid is not, or no longer, this runner's child) cannot happen
    while the runner alone reaps the command; it reads as not reaped, so the
    group is never proven empty from it (fail closed).
    """
    try:
        done, status = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return None
    if done != pid:
        return None
    return status


def send_kill(pid: int, leader_reaped: bool) -> None:
    # The pgid is the command's pid; while the command is unreaped its pid pins
    # the pgid, so the group kill cannot reach a reused group.
    try:
        os.killpg(pid, signal.SIGKILL)
    except PermissionError:
        if not leader_reaped:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    except OSError:
        pass


def terminate_group(pid: int) -> bool:
    """Kill the command's process group; True only when proven empty within the grace."""
    send_kill(pid, leader_reaped=False)
    give_up = time.monotonic() + GRACE_SECONDS
    reaped = False
    while True:
        if not reaped:
            reaped = try_reap(pid) is not None
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            if reaped:
                return True
        except OSError:
            # EPERM: on macOS a group holding only the unreaped command (a
            # zombie) answers EPERM, and so does a real refusal. Not proof.
            pass
        if time.monotonic() >= give_up:
            return False
        send_kill(pid, reaped)
        time.sleep(TICK_SECONDS)


def report_unproven(pid: int, cause: str) -> None:
    print(
        f"bounded-run: kill unproven: process group {pid} ({cause}) was not proven "
        f"empty within {GRACE_SECONDS:g}s",
        file=sys.stderr,
        flush=True,
    )


def die_by_signal(signum: int) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    return 128 + signum


def run(deadline: float, command: list[str]) -> int:
    install_stop_handlers()
    if stop_received:
        return die_by_signal(stop_received[0])
    try:
        child = subprocess.Popen(command, start_new_session=True)
    except OSError:
        if stop_received:
            return die_by_signal(stop_received[0])
        return SPAWN_FAILED
    pid = child.pid
    # The runner reaps the command itself; each return marks the Popen object
    # done so it never waits on the pid again.
    while True:
        status = try_reap(pid)
        if status is not None:
            child.returncode = exit_status(status)
            return exit_status(status)
        if stop_received:
            signum = stop_received[0]
            if not terminate_group(pid):
                report_unproven(pid, f"stopped by signal {signum}")
            child.returncode = -signal.SIGKILL
            return die_by_signal(signum)
        now = time.monotonic()
        if now >= deadline:
            proven = terminate_group(pid)
            child.returncode = -signal.SIGKILL
            if not proven:
                report_unproven(pid, "deadline passed")
            # A stop signal recorded while the group was being killed still
            # wins: the runner dies by it instead of returning 124 or 125.
            if stop_received:
                return die_by_signal(stop_received[0])
            if proven:
                return TIMED_OUT
            return KILL_UNPROVEN
        time.sleep(min(TICK_SECONDS, deadline - now))


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "--deadline-in":
        seconds = parse_deadline(argv[1])
        if seconds <= 0:
            return 2
        print(f"{time.monotonic() + seconds:.3f}")
        return 0
    if len(argv) == 2 and argv[0] == "--remaining":
        left = parse_deadline(argv[1]) - time.monotonic()
        if left <= 0:
            return TIMED_OUT
        print(math.ceil(left))
        return 0
    if len(argv) < 3 or argv[1] != "--":
        return 2
    deadline = parse_deadline(argv[0])
    command = argv[2:]
    if deadline - time.monotonic() <= 0:
        return TIMED_OUT
    return run(deadline, command)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
