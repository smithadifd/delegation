#!/usr/bin/env python3
"""Wait at most 30 minutes for one of the named files in a directory."""

import os
import pathlib
import select
import sys
import time

root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
names = sys.argv[2:]
if not names:
    sys.exit("usage: wait-reply.py <dir> <filename> [<filename> ...]")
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
