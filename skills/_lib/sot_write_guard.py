"""Shared read and write helpers for tools that edit a Markdown source of truth.

Three helpers, all safe to call with no event log present:

``sot_write_lock(target, *, caller, timeout=...)``
    Context manager: an advisory ``fcntl.flock`` on a sibling lock file of
    ``target``. Writers hold it across the cutover check and the replace, and
    a receipt publisher takes the same lock, so the two cannot interleave. The
    wait is bounded; on timeout it raises ``SotWriteRefused`` naming the
    caller and the lock file.

``read_sot_markdown(path)``
    Read the Markdown through the shadow-read seam. Markdown stays the
    authority; a present, matching event import is checked for parity and a
    divergent one raises ``ShadowParityError``.

``refuse_if_cut_over(target, *, repo, caller)``
    Call immediately before writing ``target``. Raises ``SotWriteRefused``
    when an ``authority.cutover`` receipt for that path is effective. With
    no receipt it returns ``None`` and the caller writes exactly as it did
    before.

"Effective" is the event log's own rule: ``sot_events.rebuilder._effective``
at the current time, so a future-dated, superseded or tombstoned receipt does
not count. An unreadable event log refuses the write, because the absence of a
receipt cannot be shown.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import time

_LIB = str(Path(__file__).resolve().parent)
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

from sot_events.shadow_read import ShadowParityError  # noqa: E402,F401  (re-exported)

EVENT_ROOT = ("ledger", "events", "v1")
LOCK_TIMEOUT_SECONDS = 10.0
_LOCK_POLL_SECONDS = 0.02


class SotWriteRefused(RuntimeError):
    """A write was refused because the event log now holds authority."""

    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__(message)


def lock_path_for(target) -> Path:
    """The sibling lock file of ``target``: ``.<name>.sot-lock`` beside it."""
    target = Path(target)
    return target.with_name(f".{target.name}.sot-lock")


@contextmanager
def sot_write_lock(target, *, caller: str, timeout: float | None = None):
    """Hold the advisory write lock for ``target`` for the ``with`` body.

    The lock is a ``flock`` on a sibling file, never on ``target`` itself
    (which a writer replaces by rename). A holder may unlink the lock path as
    its final action. After acquiring the flock, each waiter verifies that its
    descriptor and the current path still name the same device and inode. A
    stale descriptor is closed and the open-and-lock attempt is retried under
    the original deadline.

    Waits up to ``timeout`` seconds (default ``LOCK_TIMEOUT_SECONDS``), then
    raises ``SotWriteRefused`` with reason ``lock-timeout`` naming ``caller``
    and the lock file.
    """
    if timeout is None:
        timeout = LOCK_TIMEOUT_SECONDS
    path = lock_path_for(target)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        except OSError as exc:
            raise SotWriteRefused(
                "lock-unavailable",
                f"{caller} refused to write {target}: the write lock {path} cannot "
                f"be opened ({exc.strerror or exc})",
            ) from exc
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                        raise SotWriteRefused(
                            "lock-unavailable",
                            f"{caller} refused to write {target}: the write lock "
                            f"{path} cannot be taken ({exc.strerror or exc})",
                        ) from exc
                    if time.monotonic() >= deadline:
                        raise SotWriteRefused(
                            "lock-timeout",
                            f"{caller} refused to write {target}: the write lock "
                            f"{path} is held by another writer (waited {timeout:g}s)",
                        ) from exc
                    time.sleep(_LOCK_POLL_SECONDS)

            try:
                held = os.fstat(fd)
            except OSError as exc:
                raise SotWriteRefused(
                    "lock-unavailable",
                    f"{caller} refused to write {target}: the write lock {path} cannot "
                    f"be inspected ({exc.strerror or exc})",
                ) from exc
            try:
                named = os.stat(path)
            except FileNotFoundError:
                named = None
            except OSError as exc:
                raise SotWriteRefused(
                    "lock-unavailable",
                    f"{caller} refused to write {target}: the write lock {path} cannot "
                    f"be inspected ({exc.strerror or exc})",
                ) from exc

            if named is not None and (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino):
                yield
                return
        finally:
            os.close(fd)

        if time.monotonic() >= deadline:
            raise SotWriteRefused(
                "lock-timeout",
                f"{caller} refused to write {target}: the write lock "
                f"{path} changed while it was being acquired (waited {timeout:g}s)",
            )


def repo_for(path) -> Path | None:
    """Nearest ancestor of ``path`` that holds an event log, else ``None``."""
    for parent in Path(path).resolve().parents:
        if parent.joinpath(*EVENT_ROOT).is_dir():
            return parent
    return None


def _git(repo: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def read_sot_markdown(path):
    """Return the file's bytes (a ``ShadowRead``) after the shadow parity check.
    Opens ``path`` by name; a caller that already holds a validated descriptor
    uses ``check_sot_bytes`` instead.

    The check runs only when the file sits in a repo with an event log and the
    working copy matches ``HEAD``; an edited working copy is reported as
    ``shadow=skipped-dirty`` rather than failed, because parity is defined
    against a committed SHA.
    """
    return check_sot_bytes(path, Path(path).read_bytes())


def check_sot_bytes(path, data: bytes):
    """Parity-check ``data``, which the caller read from ``path``, and return it.

    The returned bytes are always ``data`` itself, never a second read of the
    name. The seam reads ``path`` again to compare, so if the file changed
    between the caller's read and that comparison the two differ and this
    raises ``ShadowParityError("source-changed-during-read")`` rather than
    vouching for bytes it did not check.
    """
    from sot_events.shadow_read import ShadowRead, read_sot

    path = Path(path)
    repo = repo_for(path)
    if repo is None:
        return ShadowRead(data, shadow="unavailable")
    sha = _git(repo, "rev-parse", "HEAD")
    if sha is None:
        return ShadowRead(data, shadow="unavailable")
    status = _git(repo, "status", "--porcelain", "--", str(path.resolve()))
    if status is None or status:
        return ShadowRead(data, shadow="skipped-dirty")
    checked = read_sot(path, repo=repo, sha=sha)
    if bytes(checked) != data:
        raise ShadowParityError("source-changed-during-read")
    return ShadowRead(data, shadow=checked.shadow)


def refuse_if_cut_over(target, *, repo, caller: str, now: str | None = None) -> None:
    """Raise ``SotWriteRefused`` if an effective cutover covers ``target``.

    ``repo`` is the repository whose ``ledger/events/v1`` holds the receipts
    (``None`` means no event log, so nothing to refuse). ``caller`` names the
    writer in the refusal message. ``now`` is for tests.
    """
    if repo is None:
        return None
    root = Path(repo).joinpath(*EVENT_ROOT)
    if not root.is_dir():
        return None
    from sot_events.rebuilder import _effective, load_event_set
    from sot_events.validator import EventInvalid

    try:
        event_set = load_event_set(root)
    except EventInvalid as exc:
        raise SotWriteRefused(
            "event-log-invalid",
            f"{caller} refused to write {target}: the event log is unreadable "
            f"({exc.reason}), so a cutover cannot be ruled out",
        ) from exc
    except OSError as exc:
        raise SotWriteRefused(
            "event-log-unreadable",
            f"{caller} refused to write {target}: the event log is unreadable "
            f"({exc.strerror or exc}), so a cutover cannot be ruled out",
        ) from exc
    if now is None:
        now = (datetime.now(timezone.utc)
               .isoformat(timespec="milliseconds").replace("+00:00", "Z"))
    try:
        relative = Path(target).resolve().relative_to(Path(repo).resolve()).as_posix()
    except ValueError:
        relative = None
    current, _next = _effective(event_set.events, now)
    for event in current.values():
        if event["kind"] != "authority.cutover":
            continue
        fields = event["payload"]["fields"]
        if relative is not None and fields.get("target_path") == relative:
            raise SotWriteRefused(
                "authority-cutover",
                f"{caller} refused to write {target}: an authority.cutover "
                f"receipt ({event['event_id']}) is effective, so the event log "
                f"is the authority and this Markdown must not be edited",
            )
    return None
