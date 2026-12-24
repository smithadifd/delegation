"""The shared read/write helpers for tools that edit a Markdown source of truth."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))

import sot_write_guard as guard  # noqa: E402
from sot_events import importer  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "sot_events" / "valid"
TARGET = "roadmaps/wave-current.md"
SOURCE = b"# Current state\n\nPlain text A\n"
NOW = "2026-10-01T12:00:00.000Z"


def _place(repo: Path, event: dict) -> Path:
    recorded = event["recorded_at"]
    out = repo / "ledger" / "events" / "v1" / recorded[:4] / recorded[5:7] / f"{event['event_id']}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(event, ensure_ascii=False) + "\n")
    return out


def cutover(target: str = TARGET, **over) -> dict:
    event = json.loads((FIXTURES / "authority-cutover.json").read_text())
    event["payload"]["fields"]["target_path"] = target
    event.update(over)
    return event


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "roadmaps").mkdir(parents=True)
    (root / TARGET).write_bytes(SOURCE)
    return root


def _commit(repo: Path) -> str:
    _git(repo, "init", "-q")
    _git(repo, "add", TARGET)
    _git(repo, "commit", "-q", "-m", "x")
    return _git(repo, "rev-parse", "HEAD")


def test_no_event_log_allows_the_write(repo: Path) -> None:
    assert guard.refuse_if_cut_over(repo / TARGET, repo=repo, caller="w", now=NOW) is None
    assert guard.refuse_if_cut_over(repo / TARGET, repo=None, caller="w", now=NOW) is None


def test_effective_cutover_refuses_by_name(repo: Path) -> None:
    _place(repo, cutover())
    with pytest.raises(guard.SotWriteRefused, match="my-writer refused to write") as caught:
        guard.refuse_if_cut_over(repo / TARGET, repo=repo, caller="my-writer", now=NOW)
    assert caught.value.reason == "authority-cutover"


def test_cutover_for_another_path_does_not_refuse(repo: Path) -> None:
    # The validator only admits a cutover for the wave file, so the other path
    # is the writer's target and the receipt stays the wave file's.
    other = repo / "roadmaps" / "other.md"
    other.write_text("x\n")
    _place(repo, cutover())
    assert guard.refuse_if_cut_over(other, repo=repo, caller="w", now=NOW) is None
    assert guard.refuse_if_cut_over(Path("/elsewhere/file.md"), repo=repo, caller="w", now=NOW) is None


def test_cutover_not_yet_recorded_is_not_effective(repo: Path) -> None:
    _place(repo, cutover())  # recorded 2025-10-04
    assert guard.refuse_if_cut_over(repo / TARGET, repo=repo, caller="w",
                                    now="2025-01-01T00:00:00.000Z") is None
    with pytest.raises(guard.SotWriteRefused):
        guard.refuse_if_cut_over(repo / TARGET, repo=repo, caller="w",
                                 now="2025-10-05T00:00:00.000Z")


def test_unreadable_event_log_refuses(repo: Path) -> None:
    out = _place(repo, cutover())
    out.write_text("{not json")
    with pytest.raises(guard.SotWriteRefused) as caught:
        guard.refuse_if_cut_over(repo / TARGET, repo=repo, caller="w", now=NOW)
    assert caught.value.reason == "event-log-invalid"


def test_unreadable_event_log_filesystem_error_refuses(repo: Path) -> None:
    out = _place(repo, cutover())
    out.chmod(0o000)
    try:
        with pytest.raises(guard.SotWriteRefused) as caught:
            guard.refuse_if_cut_over(repo / TARGET, repo=repo, caller="w", now=NOW)
        assert caught.value.reason == "event-log-unreadable"
        assert "the event log is unreadable" in str(caught.value)
    finally:
        out.chmod(0o644)

def test_repo_for_finds_the_nearest_event_log(repo: Path) -> None:
    assert guard.repo_for(repo / TARGET) is None
    _place(repo, cutover())
    assert guard.repo_for(repo / TARGET) == repo.resolve()


def test_read_without_a_log_is_plain_markdown(repo: Path) -> None:
    result = guard.read_sot_markdown(repo / TARGET)
    assert result == SOURCE
    assert result.shadow == "unavailable"


def test_read_checks_parity_against_a_matching_import(repo: Path) -> None:
    sha = _commit(repo)
    for event in importer._events(sha, SOURCE, 1_780_056_000):
        _place(repo, event)
    result = guard.read_sot_markdown(repo / TARGET)
    assert result == SOURCE
    assert result.shadow == "passed"


def test_read_raises_when_the_import_diverges(repo: Path) -> None:
    sha = _commit(repo)
    for event in importer._events(sha, b"# Current state\n\nPlain text B\n", 1_780_056_000):
        _place(repo, event)
    with pytest.raises(guard.ShadowParityError, match="body-mismatch"):
        guard.read_sot_markdown(repo / TARGET)


def test_read_of_an_edited_working_copy_skips_parity(repo: Path) -> None:
    sha = _commit(repo)
    for event in importer._events(sha, SOURCE, 1_780_056_000):
        _place(repo, event)
    (repo / TARGET).write_bytes(SOURCE + b"edit\n")
    result = guard.read_sot_markdown(repo / TARGET)
    assert result == SOURCE + b"edit\n"
    assert result.shadow == "skipped-dirty"


def test_check_bytes_raises_parity_error_when_caller_bytes_differ_from_clean_head(repo: Path) -> None:
    sha = _commit(repo)
    for event in importer._events(sha, SOURCE, 1_780_056_000):
        _place(repo, event)
    assert guard.check_sot_bytes(repo / TARGET, SOURCE).shadow == "passed"
    caller_bytes = b"# Current state\n\nStale caller bytes\n"
    with pytest.raises(guard.ShadowParityError, match="source-changed-during-read"):
        guard.check_sot_bytes(repo / TARGET, caller_bytes)


def test_check_bytes_returns_callers_bytes_with_skipped_dirty_on_disk_edit(repo: Path) -> None:
    sha = _commit(repo)
    for event in importer._events(sha, SOURCE, 1_780_056_000):
        _place(repo, event)
    (repo / TARGET).write_bytes(SOURCE + b"disk modification\n")
    caller_bytes = SOURCE
    result = guard.check_sot_bytes(repo / TARGET, caller_bytes)
    assert result == caller_bytes
    assert result.shadow == "skipped-dirty"


# --- the shared write lock --------------------------------------------------- #

def test_default_lock_timeout_is_ten_seconds() -> None:
    assert guard.LOCK_TIMEOUT_SECONDS == 10.0


def test_lock_file_is_a_sibling_and_is_left_in_place(repo: Path) -> None:
    target = repo / TARGET
    with guard.sot_write_lock(target, caller="w"):
        assert guard.lock_path_for(target) == repo / "roadmaps" / ".wave-current.md.sot-lock"
        assert guard.lock_path_for(target).exists()
    assert guard.lock_path_for(target).exists()
    assert target.read_bytes() == SOURCE


def test_two_concurrent_writers_serialize(repo: Path) -> None:
    import threading
    import time

    target = repo / TARGET
    log: list[str] = []
    first_in = threading.Event()

    def first() -> None:
        with guard.sot_write_lock(target, caller="first"):
            log.append("first-enter")
            first_in.set()
            time.sleep(0.3)
            log.append("first-exit")

    def second() -> None:
        first_in.wait(5)
        with guard.sot_write_lock(target, caller="second", timeout=5):
            log.append("second-enter")
            log.append("second-exit")

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert log == ["first-enter", "first-exit", "second-enter", "second-exit"]


def test_waiter_revalidates_unlinked_inode_before_entering(repo: Path, monkeypatch) -> None:
    import threading

    target = repo / TARGET
    lock_path = guard.lock_path_for(target)
    first_entered = threading.Event()
    waiter_opened = threading.Event()
    path_unlinked = threading.Event()
    replacement_entered = threading.Event()
    waiter_acquired_old_inode = threading.Event()
    allow_waiter_to_validate = threading.Event()
    waiter_progressed = threading.Event()
    release_replacement = threading.Event()
    state_lock = threading.Lock()
    active: set[str] = set()
    overlaps: list[tuple[str, set[str]]] = []
    errors: list[BaseException] = []

    real_open = guard.os.open
    waiter_open_count = 0

    def tracked_open(path, flags, mode=0o777):
        nonlocal waiter_open_count
        fd = real_open(path, flags, mode)
        if threading.current_thread().name == "waiter":
            with state_lock:
                waiter_open_count += 1
                count = waiter_open_count
            if count == 1:
                waiter_opened.set()
            else:
                waiter_progressed.set()
        return fd

    real_flock = guard.fcntl.flock
    waiter_has_acquired = False

    def tracked_flock(fd, operation):
        nonlocal waiter_has_acquired
        result = real_flock(fd, operation)
        if threading.current_thread().name == "waiter" and not waiter_has_acquired:
            waiter_has_acquired = True
            waiter_acquired_old_inode.set()
            if not allow_waiter_to_validate.wait(5):
                raise AssertionError("waiter was not allowed to validate its old inode")
        return result

    monkeypatch.setattr(guard.os, "open", tracked_open)
    monkeypatch.setattr(guard.fcntl, "flock", tracked_flock)

    def first() -> None:
        with guard.sot_write_lock(target, caller="first", timeout=5):
            first_entered.set()
            if not waiter_opened.wait(5):
                raise AssertionError("waiter did not open the original lock inode")
            lock_path.unlink()
            path_unlinked.set()
            if not replacement_entered.wait(5):
                raise AssertionError("replacement writer did not acquire the new inode")

    def waiter() -> None:
        if not first_entered.wait(5):
            raise AssertionError("first writer did not acquire the lock")
        with guard.sot_write_lock(target, caller="waiter", timeout=5):
            with state_lock:
                if active:
                    overlaps.append(("waiter", set(active)))
                active.add("waiter")
            waiter_progressed.set()
            with state_lock:
                active.remove("waiter")

    def replacement() -> None:
        if not path_unlinked.wait(5):
            raise AssertionError("first writer did not unlink the lock path")
        with guard.sot_write_lock(target, caller="replacement", timeout=5):
            with state_lock:
                if active:
                    overlaps.append(("replacement", set(active)))
                active.add("replacement")
            replacement_entered.set()
            if not release_replacement.wait(5):
                raise AssertionError("replacement writer was not released")
            with state_lock:
                active.remove("replacement")

    def capture_errors(function) -> None:
        try:
            function()
        except BaseException as exc:
            errors.append(exc)
            first_entered.set()
            waiter_opened.set()
            path_unlinked.set()
            replacement_entered.set()
            waiter_acquired_old_inode.set()
            waiter_progressed.set()
            allow_waiter_to_validate.set()
            release_replacement.set()

    threads = [
        threading.Thread(target=capture_errors, args=(first,), name="first"),
        threading.Thread(target=capture_errors, args=(waiter,), name="waiter"),
        threading.Thread(target=capture_errors, args=(replacement,), name="replacement"),
    ]
    for thread in threads:
        thread.start()
    acquired_old = waiter_acquired_old_inode.wait(5)
    allow_waiter_to_validate.set()
    progressed = waiter_progressed.wait(5)
    release_replacement.set()
    for thread in threads:
        thread.join(10)

    assert acquired_old, "waiter did not acquire the unlinked original inode"
    assert progressed, "waiter neither retried nor entered its critical section"
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert overlaps == []


def test_a_held_lock_past_the_timeout_refuses_by_name(repo: Path) -> None:
    target = repo / TARGET
    with guard.sot_write_lock(target, caller="holder"):
        with pytest.raises(guard.SotWriteRefused, match="blocked-writer refused to write") as caught:
            with guard.sot_write_lock(target, caller="blocked-writer", timeout=0.2):
                raise AssertionError("the body must not run without the lock")
    assert caught.value.reason == "lock-timeout"
    assert ".wave-current.md.sot-lock" in str(caught.value)


def test_the_lock_is_released_after_a_body_raises(repo: Path) -> None:
    target = repo / TARGET
    with pytest.raises(RuntimeError):
        with guard.sot_write_lock(target, caller="w"):
            raise RuntimeError("boom")
    with guard.sot_write_lock(target, caller="w", timeout=0.2):
        pass


def test_a_lock_in_another_process_blocks_this_one(repo: Path) -> None:
    target = repo / TARGET
    code = (
        "import sys, time\n"
        f"sys.path.insert(0, {str(LIB)!r})\n"
        "import sot_write_guard as g\n"
        f"with g.sot_write_lock({str(target)!r}, caller='child'):\n"
        "    print('held', flush=True)\n"
        "    time.sleep(1.5)\n"
    )
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "held"
        with pytest.raises(guard.SotWriteRefused) as caught:
            with guard.sot_write_lock(target, caller="parent", timeout=0.2):
                pass
        assert caught.value.reason == "lock-timeout"
    finally:
        child.wait(10)
