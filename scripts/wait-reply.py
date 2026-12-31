#!/usr/bin/env python3
"""Wait at most 30 minutes for one of the named files in a directory.

`wait-reply.py <watch-scratch> --growth-warn <handoff-packet>` waits instead for
the watcher's next GROWTH-WARN lines. It has no time limit: it ends when it has
printed new lines, when the watcher is gone, when the seat is stopped, or when
the seat's handoff packet exists. `--growth-wait-status` exits 0 while such a
wait is running, else 1.
"""

import fcntl
import os
import pathlib
import select
import stat
import sys
import time


def complete_lines(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").split("\n")[:-1]
    except OSError:
        return []


def watcher_alive(root):
    try:
        pid = int((root / "watcher.pid").read_text(encoding="ascii"))
    except (OSError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True  # it exists; this shell may not signal it
    except OSError:
        return False
    return True


def growth_wait_running(root):
    try:
        fd = os.open(root / "growth-wait.lock", os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def packet_written(packet):
    """True when the seat's handoff packet is a non-empty regular file."""
    try:
        info = packet.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size > 0


def wait_for_growth(root, packet):
    # Held until this process ends, however it ends.
    fd = os.open(root / "growth-wait.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    # A status probe holds the lock for an instant, so try for a moment.
    for _ in range(20):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            time.sleep(0.1)
    else:
        print("a growth-warning wait is already running for this seat; do not start another")
        return 1
    seen_path = root / "GROWTH-WARN.seen"
    while True:
        # A seat writing its packet is handing off: its warnings are over, any
        # pending one included.
        if packet_written(packet):
            print(
                "the handoff packet exists: growth warnings are over for this seat; "
                "do not arm this wait again"
            )
            return 1
        # Judged before the read, so a warning written before the end is printed.
        ended = not watcher_alive(root) or any(
            (root / name).exists() for name in ("STOP", "done.txt")
        )
        lines = complete_lines(root / "GROWTH-WARN")
        seen = set(complete_lines(seen_path))
        new = [line for line in lines if line not in seen]
        if new:
            print("\n".join(new))
            # Never through a symlink, as with the lock file.
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
            with os.fdopen(os.open(seen_path, flags, 0o600), "w", encoding="utf-8") as seen_file:
                seen_file.write("".join(line + "\n" for line in lines))
            if not ended:
                print("Run the same command again in the background to hear the next warning.")
            return 0
        if ended:
            print("growth-warning wait over: the watcher is gone or the seat is stopped")
            return 1
        time.sleep(1)


root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
names = sys.argv[2:]
if not names:
    sys.exit("usage: wait-reply.py <dir> <filename> [<filename> ...]")
if names[0] == "--growth-warn":
    if len(names) != 2:
        sys.exit("usage: wait-reply.py <dir> --growth-warn <handoff-packet>")
    sys.exit(wait_for_growth(root, pathlib.Path(names[1])))
if names == ["--growth-wait-status"]:
    sys.exit(0 if growth_wait_running(root) else 1)
if any(pathlib.Path(name).name != name for name in names):
    sys.exit("filename must be a basename")
timeout = min(int(os.environ.get("WAIT_REPLY_TIMEOUT_SECONDS", "1800")), 1800)
deadline = time.monotonic() + timeout
fd = os.open(root, os.O_RDONLY)
if not hasattr(select, "kqueue"):
    # No kqueue here (Linux): look again after a short sleep. The time left is
    # read before each look, so the last look is never before the deadline.
    while True:
        remaining = deadline - time.monotonic()
        for name in names:
            target = root / name
            if not target.is_symlink() and target.is_file():
                print(name)
                sys.exit(0)
        if remaining <= 0:
            sys.exit(1)
        time.sleep(min(remaining, 0.5))
queue = select.kqueue()
event = select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR, fflags=select.KQ_NOTE_WRITE)
queue.control([event], 0, 0)
try:
    while True:
        for name in names:
            target = root / name
            if not target.is_symlink() and target.is_file():
                print(name)
                sys.exit(0)
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not queue.control(None, 1, remaining):
            sys.exit(1)
finally:
    queue.close()
    os.close(fd)
