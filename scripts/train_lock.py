"""Cooperative train exclusion. The open marker is not the mutex.

The directory and sidecar survive even a failed formation. Never unlock an
open file description explicitly: a surviving child may still be using it.
"""
from __future__ import annotations

import fcntl
import os
import re
import stat
from contextlib import ExitStack, contextmanager

TRAIN_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}")
MANIFEST = "train.json"
SIDE = ".lock"


def _private(info, kind, mode):
    return (kind(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == mode)


def _unavailable(refuse, path, detail):
    refuse(f"train_manifest_lock_unavailable: {path}: {detail}")


def _canonical(path):
    directory, name = os.path.split(path)
    trains, train_id = os.path.split(directory)
    scratch, folder = os.path.split(trains)
    if name != MANIFEST or folder != "trains" or TRAIN_ID.fullmatch(train_id) is None:
        raise ValueError("expected <scratch>/trains/<train id>/train.json")
    # Allow scratch aliases, not redirects at either of the two owned levels.
    canonical = os.path.join(os.path.realpath(scratch or ".", strict=True), folder, train_id)
    if os.path.realpath(directory) != canonical:
        raise ValueError("train directory redirected")
    return canonical


class Guard:
    def __init__(self, refuse, path, directory, dir_fd, fd, inherited):
        self.requested = path
        self.refuse = refuse
        self.directory = directory
        self.path = os.path.join(directory, MANIFEST)
        self.dir_fd = dir_fd
        self.fd = fd
        self.binding = os.fstat(dir_fd)
        self.side = os.fstat(fd)
        self.check(path)
        if inherited is not None and self.handoff() != inherited:
            raise ValueError("wrong train handoff")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            refuse(f"train_manifest_busy: {directory}; retry after the active operation ends")
        self.check(path)

    def check(self, path):
        """Return the directory fd only for this live operation and manifest."""
        try:
            if (self.fd is None or _canonical(self.requested) != self.directory
                    or (path != self.requested and _canonical(path) != self.directory)):
                raise ValueError("wrong operation")
            directory = os.fstat(self.dir_fd)
            if (not _private(directory, stat.S_ISDIR, 0o700)
                    or not os.path.samestat(directory, self.binding)
                    or not os.path.samestat(directory, os.lstat(self.directory))):
                raise ValueError("unsafe or changed train directory")
            side = os.fstat(self.fd)
            named = os.stat(SIDE, dir_fd=self.dir_fd, follow_symlinks=False)
            if (not _private(side, stat.S_ISREG, 0o600) or side.st_nlink != 1
                    or not os.path.samestat(side, self.side) or not os.path.samestat(side, named)):
                raise ValueError("unsafe or changed sidecar")
        except (OSError, ValueError) as exc:
            _unavailable(self.refuse, path, exc)
        return self.dir_fd

    def handoff(self):
        # Canonical decimal fd:device:inode:directory, with the path last so
        # even a colon inside a scratch path round-trips without escaping.
        self.check(self.path)
        return f"{self.fd}:{self.binding.st_dev}:{self.binding.st_ino}:{self.directory}"

    def inherit(self):
        self.check(self.path)
        return (self.fd,)


def _open_directory(directory, provision):
    if provision:
        try:
            os.mkdir(directory, 0o700)
        except FileExistsError:
            if provision != "recover":
                raise
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if not _private(os.fstat(fd), stat.S_ISDIR, 0o700):
            raise ValueError("unsafe train directory")
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextmanager
def operation(path, refuse, *, provision=None, borrow=None, inherited=None):
    """Own a new operation, borrow in-process, or adopt a supervisor's fd."""
    if borrow is not None:
        if not isinstance(borrow, Guard):
            _unavailable(refuse, path, "invalid borrowed guard")
        borrow.check(path)
        yield borrow
        return
    with ExitStack() as stack:
        try:
            directory = _canonical(path)
            if inherited is not None:
                token = inherited.partition(":")[0]
                if not token.isascii() or not token.isdecimal() or int(token) < 3:
                    raise ValueError("missing lock descriptor")
                fd = int(token)
                os.fstat(fd)  # reject closed descriptors before opening anything
                stack.callback(os.close, fd)
            dir_fd = _open_directory(directory, provision)
            stack.callback(os.close, dir_fd)
            if inherited is None:
                flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
                fd = os.open(SIDE, flags, 0o600, dir_fd=dir_fd)
                stack.callback(os.close, fd)
            guard = Guard(refuse, path, directory, dir_fd, fd, inherited)
        except (OSError, ValueError, OverflowError) as exc:
            _unavailable(refuse, path, exc)
        try:
            yield guard
        finally:
            guard.fd = None
