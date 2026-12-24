from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time

import pytest

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))

from sot_events import importer  # noqa: E402
from sot_events.rebuilder import (  # noqa: E402
    IndexRefused,
    load_event_set,
    main,
    open_fresh_index,
    rebuild_index,
    render_bytes,
)
from sot_events.validator import EventInvalid  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "sot_events"
LIVE_SOT_SLICE = FIXTURES / "live-wave-current-slice.md"
REPEATED_HEADING_SOURCE = b"""# Current state

## Queue AA \xe2\x80\x94 charted 2026-09-01

First body.

## Queue AA \xe2\x80\x94 charted 2026-09-02

Repeated body.
"""
CRLF_SOURCE = (
    b"# Current state\r\n\r\n"
    b"## Queue AA \xe2\x80\x94 charted 2026-09-01\r\n\r\n"
    b"Body with an em dash \xe2\x80\x94 and no final newline"
)


def _event_root(tmp_path: Path, source: bytes) -> Path:
    root = tmp_path / "events" / "ledger" / "events" / "v1"
    events = importer._events("1" * 40, source, 1_780_056_000)
    for event in events:
        path = root / event["recorded_at"][:4] / event["recorded_at"][5:7]
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{event['event_id']}.json").write_text(
            json.dumps(event, indent=2, ensure_ascii=False) + "\n"
        )
    return root


def _rewrite_event(event_root: Path, mutation: str) -> None:
    event_file = next(event_root.rglob("*.json"))
    event = json.loads(event_file.read_text())
    if mutation == "recorded-at-missing":
        del event["recorded_at"]
    elif mutation == "recorded-at-null":
        event["recorded_at"] = None
    elif mutation == "recorded-at-int":
        event["recorded_at"] = 2026
    elif mutation == "bad-segment-base64":
        event["payload"]["render_segments"][0]["utf8_base64"] = "***"
    elif mutation == "segment-base64-int":
        event["payload"]["render_segments"][0]["utf8_base64"] = 123
    else:
        raise AssertionError(f"unknown event mutation: {mutation}")
    event_file.write_text(json.dumps(event, indent=2) + "\n")


@pytest.mark.parametrize(
    ("mutation", "event_reason", "reader_reason"),
    [
        pytest.param(
            "recorded-at-missing",
            "bad-type",
            "event-log-invalid:bad-type",
            id="recorded-at-missing",
        ),
        pytest.param(
            "recorded-at-null",
            "bad-type",
            "event-log-invalid:bad-type",
            id="recorded-at-null",
        ),
        pytest.param(
            "segment-base64-int",
            "invalid-render-segment",
            "event-log-invalid:invalid-render-segment",
            id="segment-base64-int",
        ),
        pytest.param(
            "recorded-at-int",
            "bad-type",
            "event-log-invalid:bad-type",
            id="recorded-at-int",
        ),
        pytest.param(
            "bad-segment-base64",
            "invalid-render-segment",
            "event-log-invalid:invalid-render-segment",
            id="bad-segment-base64",
        ),
    ],
)
def test_invalid_event_values_are_named_refusals(
    tmp_path: Path,
    mutation: str,
    event_reason: str,
    reader_reason: str,
) -> None:
    event_root = _event_root(tmp_path, REPEATED_HEADING_SOURCE)
    index_path = tmp_path / "index.sqlite"
    rebuild_index(event_root, index_path)
    _rewrite_event(event_root, mutation)

    with pytest.raises(EventInvalid, match=f"^{event_reason}$"):
        load_event_set(event_root)
    assert _refusal(event_root, index_path) == reader_reason

    result = subprocess.run(
        [
            sys.executable,
            str(LIB / "sot_events" / "rebuilder.py"),
            "--events",
            str(event_root),
            "--index",
            str(index_path),
        ],
        cwd=LIB,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stderr == f"REFUSED: {event_reason}\n"
    assert "Traceback" not in result.stderr


def _refusal(event_root: Path, index_path: Path) -> str | None:
    try:
        connection = open_fresh_index(event_root, index_path)
    except IndexRefused as exc:
        return exc.reason
    connection.close()
    return None


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param("missing", "index-missing", id="missing"),
        pytest.param("partial", "index-partial", id="partial"),
        pytest.param(
            "wrong-index-version",
            "index-schema-version",
            id="wrong-index-version",
        ),
        pytest.param(
            "wrong-event-version",
            "index-schema-version",
            id="wrong-event-version",
        ),
        pytest.param(
            "wrong-generator-version",
            "index-schema-version",
            id="wrong-generator-version",
        ),
        pytest.param("segments-deleted", "index-partial", id="segments-deleted"),
        pytest.param("segment-altered", "index-partial", id="segment-altered"),
        pytest.param("stale", "index-stale", id="stale"),
        pytest.param(
            "invalid-event-log",
            "event-log-invalid:invalid-json",
            id="invalid-event-log",
        ),
        pytest.param("fresh", None, id="fresh"),
    ],
)
def test_reader_refusal_matrix(
    tmp_path: Path, case: str, expected: str | None
) -> None:
    event_root = _event_root(tmp_path, REPEATED_HEADING_SOURCE)
    index_path = tmp_path / "index.sqlite"
    if case != "missing":
        rebuild_index(event_root, index_path)
    if case == "partial":
        connection = sqlite3.connect(index_path)
        connection.execute("PRAGMA ignore_check_constraints=ON")
        connection.execute("UPDATE metadata SET complete = 0")
        connection.commit()
        connection.close()
    elif case == "wrong-index-version":
        connection = sqlite3.connect(index_path)
        connection.execute("UPDATE metadata SET index_schema_version = 2")
        connection.commit()
        connection.close()
    elif case == "wrong-event-version":
        connection = sqlite3.connect(index_path)
        connection.execute("UPDATE metadata SET event_schema_version = 2")
        connection.commit()
        connection.close()
    elif case == "wrong-generator-version":
        connection = sqlite3.connect(index_path)
        connection.execute("UPDATE metadata SET generator_version = 'other'")
        connection.commit()
        connection.close()
    elif case == "segments-deleted":
        connection = sqlite3.connect(index_path)
        connection.execute("DELETE FROM event_segments")
        connection.commit()
        connection.close()
    elif case == "segment-altered":
        connection = sqlite3.connect(index_path)
        connection.execute(
            "UPDATE event_segments SET utf8_base64 = 'YWx0ZXJlZA==' "
            "WHERE rowid = (SELECT min(rowid) FROM event_segments)"
        )
        connection.commit()
        connection.close()
    elif case == "stale":
        event_file = next(event_root.rglob("*.json"))
        event = json.loads(event_file.read_text())
        event["producer"]["version"] = "changed-after-build"
        event_file.write_text(json.dumps(event, indent=2) + "\n")
    elif case == "invalid-event-log":
        event_file = next(event_root.rglob("*.json"))
        event_file.write_text("{not-json")

    actual = _refusal(event_root, index_path)

    assert actual == expected, (
        f"{case} index admission returned {actual!r}; expected {expected!r}"
    )


def test_kill_before_replace_preserves_index_and_ignores_temp_file(
    tmp_path: Path,
) -> None:
    event_root = _event_root(tmp_path, REPEATED_HEADING_SOURCE)
    index_path = tmp_path / "index.sqlite"
    rebuild_index(event_root, index_path, evaluated_at="2026-09-29T13:00:00.000Z")
    before = index_path.read_bytes()
    marker = tmp_path / "ready"
    env = os.environ.copy()
    env["SOT_REBUILDER_PAUSE_FILE"] = str(marker)
    process = subprocess.Popen(
        [
            sys.executable,
            str(LIB / "sot_events" / "rebuilder.py"),
            "--events",
            str(event_root),
            "--index",
            str(index_path),
            "--evaluated-at",
            "2026-09-29T14:00:00.000Z",
        ],
        cwd=LIB,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 10
    while not marker.exists() and time.monotonic() < deadline:
        if process.poll() is not None:
            stdout, stderr = process.communicate()
            pytest.fail(f"rebuilder exited before pause: {stdout}{stderr}")
        time.sleep(0.01)
    assert marker.exists(), "rebuilder did not reach the pre-replace pause"
    process.send_signal(signal.SIGKILL)
    process.wait(timeout=5)

    assert index_path.read_bytes() == before, "published index changed before replace"
    leftovers = list(tmp_path.glob(".index.sqlite.tmp.*"))
    assert leftovers, "kill did not leave the completed temporary database"
    leftovers[0].write_bytes(b"not a SQLite database")
    try:
        connection = open_fresh_index(event_root, index_path)
    except IndexRefused as exc:
        pytest.fail(f"reader inspected leftover temporary file: {exc.reason}")
    try:
        assert render_bytes(connection) == REPEATED_HEADING_SOURCE, (
            "reader selected a leftover temporary database"
        )
    finally:
        connection.close()

    rebuild_index(event_root, index_path, evaluated_at="2026-09-29T14:00:00.000Z")
    assert set(leftovers).issubset(set(tmp_path.glob(".index.sqlite.tmp.*"))), (
        "successful rebuild did not safely ignore the killed build's temporary file"
    )
    connection = open_fresh_index(event_root, index_path)
    connection.close()


@pytest.mark.parametrize(
    ("label", "source"),
    [
        pytest.param("live-slice", LIVE_SOT_SLICE.read_bytes(), id="live-slice"),
        pytest.param("crlf-multibyte", CRLF_SOURCE, id="crlf-multibyte"),
        pytest.param("repeated-heading", REPEATED_HEADING_SOURCE, id="repeated-heading"),
    ],
)
def test_events_index_render_roundtrip_is_byte_identical(
    tmp_path: Path, label: str, source: bytes
) -> None:
    event_root = _event_root(tmp_path, source)
    index_path = tmp_path / "index.sqlite"
    rebuild_index(event_root, index_path)
    connection = open_fresh_index(event_root, index_path)
    try:
        actual = render_bytes(connection)
    finally:
        connection.close()

    assert actual == source, f"{label} bytes changed during index round trip"


def test_rebuild_writes_only_to_caller_index_directory(tmp_path: Path) -> None:
    event_root = _event_root(tmp_path, REPEATED_HEADING_SOURCE)
    before = set(tmp_path.iterdir())
    output = tmp_path / "caller-output"

    rebuild_index(event_root, output / "index.sqlite")

    added = set(tmp_path.iterdir()) - before
    assert added == {output}, f"unexpected paths written under temporary root: {added}"


def test_changed_event_during_rebuild_keeps_old_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    event_root = _event_root(tmp_path, REPEATED_HEADING_SOURCE)
    index_path = tmp_path / "index.sqlite"
    rebuild_index(event_root, index_path)
    before = index_path.read_bytes()
    original_load = load_event_set
    calls = 0

    def change_before_recheck(root: Path, *, validate: bool = True):
        nonlocal calls
        calls += 1
        if calls == 2:
            event_file = next(root.rglob("*.json"))
            event = json.loads(event_file.read_text())
            event["producer"]["version"] = "changed-before-publish"
            event_file.write_text(json.dumps(event, indent=2) + "\n")
        return original_load(root, validate=validate)

    monkeypatch.setattr("sot_events.rebuilder.load_event_set", change_before_recheck)
    with pytest.raises(IndexRefused, match="^index-stale$"):
        rebuild_index(event_root, index_path)

    assert calls == 2, "rebuild did not recheck the event set before publication"
    assert index_path.read_bytes() == before, "published index changed after event drift"
    assert list(tmp_path.glob(".index.sqlite.tmp.*")) == [], (
        "rejected rebuild left a temporary database"
    )


@pytest.mark.parametrize(
    ("column", "value", "expected"),
    [
        pytest.param("event_count", -1, "index-stale", id="event-count"),
        pytest.param(
            "segment_content_sha256", "0" * 64, "index-partial", id="segment-digest"
        ),
    ],
)
def test_metadata_integrity_matrix(
    tmp_path: Path, column: str, value: int | str, expected: str
) -> None:
    event_root = _event_root(tmp_path, REPEATED_HEADING_SOURCE)
    index_path = tmp_path / "index.sqlite"
    rebuild_index(event_root, index_path)
    with sqlite3.connect(index_path) as connection:
        connection.execute(f"UPDATE metadata SET {column} = ?", (value,))

    actual = _refusal(event_root, index_path)
    assert actual == expected, (
        f"tampered {column} returned {actual!r}; expected {expected!r}"
    )


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param("invalid-event-root", "invalid-json", id="invalid-event-root"),
        pytest.param(
            "roundtrip-mismatch", "roundtrip-mismatch", id="roundtrip-mismatch"
        ),
        pytest.param(
            "malformed-evaluated-at",
            "rebuild-failed",
            id="malformed-evaluated-at",
            marks=pytest.mark.xfail(
                strict=True,
                reason="main() does not catch rebuild_index()'s ValueError",
            ),
        ),
    ],
)
def test_cli_refusal_matrix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str, expected: str
) -> None:
    event_root = _event_root(tmp_path, REPEATED_HEADING_SOURCE)
    index_path = tmp_path / "index.sqlite"
    args = ["--events", str(event_root), "--index", str(index_path)]
    if case == "invalid-event-root":
        next(event_root.rglob("*.json")).write_text("{not-json")
    elif case == "roundtrip-mismatch":
        source = tmp_path / "different-source.md"
        source.write_bytes(b"different source")
        args.extend(["--check-roundtrip-source", str(source)])
    elif case == "malformed-evaluated-at":
        args.extend(["--evaluated-at", "not-a-timestamp"])

    assert main(args) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"REFUSED: {expected}\n"
