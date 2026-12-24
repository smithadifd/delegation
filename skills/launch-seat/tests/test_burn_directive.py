"""Time-boxed burn override: resolve, snapshot, echo.

Fixtures required by the contract: two-caller handoff, expiry (including
the boundary), concurrent-directive refusal, content-hash mismatch, and
the explicit-none path. No skip / xfail / importorskip.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

import burn_directive as bd

HELPER = Path(__file__).resolve().parent.parent / "burn_directive.py"
NOW = datetime(2026, 9, 24, 12, 30, 0, tzinfo=timezone.utc)
NOW_ISO = "2026-09-24T12:30:00Z"
ISSUED = "2026-09-24T12:00:00Z"
TTL_SECONDS = 3600  # expiry 2026-09-24T13:00:00Z
BOUNDARY = "2026-09-24T13:00:00Z"
BEFORE = "2026-09-24T12:59:59Z"
AFTER = "2026-09-24T13:00:01Z"


def _write_directive(
    path: Path,
    *,
    author: str = "andrew",
    reason: str = "quota_window",
    issued: str = ISSUED,
    ttl_seconds: int = TTL_SECONDS,
    pool_priority: str = "grok",
) -> bytes:
    payload = {
        "author": author,
        "reason": reason,
        "issued": issued,
        "ttl_seconds": ttl_seconds,
        "pool_priority": pool_priority,
    }
    text = json.dumps(payload, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")
    return path.read_bytes()


def _run(args: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(HELPER), *args],
        capture_output=True,
    )


# ---------------------------------------------------------------------------
# Default path
# ---------------------------------------------------------------------------


def test_default_directives_dir_is_relative_roadmaps_directives():
    assert bd.DEFAULT_DIRECTIVES_DIR == "roadmaps/directives"
    assert not os.path.isabs(bd.DEFAULT_DIRECTIVES_DIR)
    assert bd.configured_directives_dir() == "roadmaps/directives"
    assert bd.configured_directives_dir(env={"LAUNCH_SEAT_DIRECTIVES_DIR": ""}) == (
        "roadmaps/directives"
    )


def test_env_override_wins_over_the_relative_default(tmp_path):
    override = str(tmp_path / "elsewhere")
    assert (
        bd.configured_directives_dir(env={"LAUNCH_SEAT_DIRECTIVES_DIR": override})
        == override
    )
    assert bd.configured_directives_dir(explicit=override) == override


# ---------------------------------------------------------------------------
# Resolves-to-none (explicit token, never empty string)
# ---------------------------------------------------------------------------


def test_missing_directory_resolves_to_explicit_none(tmp_path):
    missing = tmp_path / "roadmaps" / "directives"
    resolved = bd.resolve_directives(missing, NOW)
    assert resolved.status == bd.NONE_TOKEN, (
        "resolves-to-none: a missing directory must resolve to none"
    )
    assert resolved.status != "", (
        "resolves-to-none: none is the token none, never an empty string"
    )
    assert resolved.echo_bytes == bd.NONE_ECHO, (
        "resolves-to-none: echo of none is the none token, never empty bytes"
    )
    assert resolved.echo_bytes != b"", (
        "resolves-to-none: empty bytes are not a none resolution"
    )


def test_empty_directory_resolves_to_explicit_none(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    resolved = bd.resolve_directives(directory, NOW)
    assert resolved.status == bd.NONE_TOKEN, (
        "resolves-to-none: an empty directory must resolve to none"
    )
    assert resolved.echo_bytes == bd.NONE_ECHO, (
        "resolves-to-none: empty directory echo is the none token"
    )


def test_none_snapshot_echo_is_the_none_token(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    receipt = tmp_path / "receipt"
    resolved = bd.snapshot(directory, receipt, NOW)
    assert resolved.status == bd.NONE_TOKEN
    assert (receipt / bd.BYTES_NAME).read_bytes() == bd.NONE_ECHO, (
        "resolves-to-none: receipt bytes are the none token"
    )
    meta = json.loads((receipt / bd.META_NAME).read_text(encoding="utf-8"))
    assert meta == {"status": "none"}
    assert bd.echo_from_receipt(receipt) == bd.NONE_ECHO


# ---------------------------------------------------------------------------
# Expiry comparison, including boundary direction
# ---------------------------------------------------------------------------


def test_unexpired_directive_is_active(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    source = _write_directive(directory / "override.json")
    resolved = bd.resolve_directives(directory, NOW)
    assert resolved.status == "active", (
        "expiry comparison: now before expiry must stay active"
    )
    assert resolved.echo_bytes == source
    assert resolved.author == "andrew"
    assert resolved.reason == "quota_window"
    assert resolved.pool_priority == "grok"
    assert resolved.expiry == datetime(2026, 9, 24, 13, 0, 0, tzinfo=timezone.utc)
    assert resolved.content_hash == bd.content_hash(source)


def test_expiry_just_before_boundary_is_active(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    _write_directive(directory / "override.json")
    resolved = bd.resolve_directives(directory, bd.parse_utc(BEFORE))
    assert resolved.status == "active", (
        "expiry comparison: now one second before expiry must stay active"
    )


def test_expiry_at_boundary_resolves_to_none(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    _write_directive(directory / "override.json")
    resolved = bd.resolve_directives(directory, bd.parse_utc(BOUNDARY))
    assert resolved.status == bd.NONE_TOKEN, (
        "expiry comparison: now at expiry must resolve to none"
    )
    assert resolved.echo_bytes == bd.NONE_ECHO, (
        "expiry comparison: expired echo is the none token, not a stale body"
    )


def test_expiry_after_boundary_resolves_to_none(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    _write_directive(directory / "override.json")
    resolved = bd.resolve_directives(directory, bd.parse_utc(AFTER))
    assert resolved.status == bd.NONE_TOKEN, (
        "expiry comparison: now after expiry must resolve to none"
    )


def test_expiry_has_lapsed_boundary_direction():
    expiry = datetime(2026, 9, 24, 13, 0, 0, tzinfo=timezone.utc)
    assert bd.expiry_has_lapsed(expiry, expiry) is True, (
        "expiry comparison: equal instants have lapsed"
    )
    assert (
        bd.expiry_has_lapsed(
            datetime(2026, 9, 24, 12, 59, 59, tzinfo=timezone.utc), expiry
        )
        is False
    ), "expiry comparison: one second before expiry has not lapsed"


def test_fractional_issued_receipt_names_actual_expiry(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    _write_directive(
        directory / "override.json",
        issued="2026-09-24T12:00:00.600000Z",
    )
    receipt = tmp_path / "receipt"
    resolved = bd.snapshot(
        directory,
        receipt,
        bd.parse_utc("2026-09-24T13:00:00Z"),
    )
    meta = json.loads((receipt / bd.META_NAME).read_text(encoding="utf-8"))
    assert meta["expiry"] == "2026-09-24T13:00:00.600000Z", (
        "receipt expiry: metadata must name the actual fractional-second expiry"
    )
    assert bd.parse_utc(meta["expiry"]) == resolved.expiry, (
        "receipt expiry: metadata and resolver must identify the same instant"
    )


def test_expired_files_do_not_count_toward_the_one_active_rule(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    _write_directive(directory / "stale.json", ttl_seconds=60)
    source = _write_directive(directory / "live.json")
    resolved = bd.resolve_directives(directory, NOW)
    assert resolved.status == "active"
    assert resolved.echo_bytes == source
    assert resolved.source_path == "live.json"


def test_two_concurrent_active_directives_refuse(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    _write_directive(directory / "one.json")
    _write_directive(directory / "two.json", reason="human_instruction")
    try:
        bd.resolve_directives(directory, NOW)
        raised = None
    except bd.DirectiveRefusal as exc:
        raised = exc
    assert raised is not None, (
        "one-active-directive: two concurrent directives must refuse"
    )
    assert raised.token == "burn_directive_concurrent", (
        "one-active-directive: two concurrent directives must refuse"
    )


def test_cli_concurrent_prints_the_named_token(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    _write_directive(directory / "one.json")
    _write_directive(directory / "two.json")
    proc = _run(["echo", "--dir", str(directory), "--now", NOW_ISO])
    assert proc.returncode == bd.EXIT_REFUSED
    assert proc.stderr.decode("utf-8").strip() == "burn_directive_concurrent", (
        "one-active-directive: CLI refusal token is burn_directive_concurrent"
    )
    assert proc.stdout == b""


def test_cli_huge_ttl_refuses_as_invalid_without_traceback(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    _write_directive(directory / "override.json", ttl_seconds=10**18)
    proc = _run(["resolve", "--dir", str(directory), "--now", NOW_ISO])
    assert proc.returncode == bd.EXIT_REFUSED
    assert proc.stderr.decode("utf-8").strip() == "burn_directive_invalid", (
        "malformed overflow TTL: CLI must emit only the named invalid refusal"
    )
    assert proc.stdout == b""


# ---------------------------------------------------------------------------
# Content-hash equality
# ---------------------------------------------------------------------------


def test_content_hash_is_sha256_of_source_bytes(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    source = _write_directive(directory / "override.json")
    resolved = bd.resolve_directives(directory, NOW)
    assert resolved.content_hash == bd.content_hash(source)
    assert resolved.content_hash.startswith("sha256:")
    assert len(resolved.content_hash) == len("sha256:") + 64


def test_hashes_match_accepts_identical_digests():
    digest = bd.content_hash(b"payload")
    assert bd.hashes_match(digest, digest) is True, (
        "content-hash equality: identical digests must match"
    )


def test_content_hash_mismatch_refuses():
    payload = b'{"author":"andrew"}\n'
    claimed = bd.content_hash(b"other-bytes")
    try:
        bd.verify_echo(payload, claimed)
        raised = None
    except bd.DirectiveRefusal as exc:
        raised = exc
    assert raised is not None, (
        "content-hash equality: a digest that does not match the bytes must refuse"
    )
    assert raised.token == "burn_directive_hash_mismatch", (
        "content-hash equality: a digest that does not match the bytes must refuse"
    )


def test_tampered_receipt_echo_refuses_hash_mismatch(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    _write_directive(directory / "override.json")
    receipt = tmp_path / "receipt"
    bd.snapshot(directory, receipt, NOW)
    bytes_path = receipt / bd.BYTES_NAME
    bytes_path.write_bytes(bytes_path.read_bytes() + b"\n")
    with pytest.raises(bd.DirectiveRefusal) as exc:
        bd.echo_from_receipt(receipt)
    assert exc.value.token == "burn_directive_hash_mismatch", (
        "content-hash equality: tampered receipt bytes must refuse"
    )


# ---------------------------------------------------------------------------
# Two-caller handoff: same bytes, same hash
# ---------------------------------------------------------------------------


def test_two_seat_handoff_byte_identical(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    source = _write_directive(directory / "override.json")
    seat_a = tmp_path / "seat-a" / "gh-state"
    seat_b = tmp_path / "seat-b" / "gh-state"
    first = bd.snapshot(directory, seat_a, NOW)
    second = bd.snapshot(directory, seat_b, NOW)
    bd.assert_byte_identical(first, second)
    assert first.echo_bytes == source, (
        "two-caller handoff: snapshot echo is byte-identical to the source"
    )
    assert second.echo_bytes == source
    assert first.content_hash == second.content_hash
    assert (seat_a / bd.BYTES_NAME).read_bytes() == source
    assert (seat_b / bd.BYTES_NAME).read_bytes() == source
    assert (seat_a / bd.BYTES_NAME).read_bytes() == (
        seat_b / bd.BYTES_NAME
    ).read_bytes()
    assert bd.echo_from_receipt(seat_a) == source
    assert bd.echo_from_receipt(seat_b) == source
    assert bd.echo_from_receipt(seat_a) == bd.echo_from_receipt(seat_b)


def test_two_seat_handoff_of_none_is_the_same_token(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    seat_a = tmp_path / "seat-a"
    seat_b = tmp_path / "seat-b"
    first = bd.snapshot(directory, seat_a, NOW)
    second = bd.snapshot(directory, seat_b, NOW)
    bd.assert_byte_identical(first, second)
    assert first.echo_bytes == bd.NONE_ECHO
    assert second.echo_bytes == bd.NONE_ECHO


def test_byte_identical_refuses_when_hashes_diverge(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    source = _write_directive(directory / "override.json")
    left = bd.resolve_directives(directory, NOW)
    right = bd.Resolution(
        status="active",
        echo_bytes=source,
        author=left.author,
        reason=left.reason,
        expiry=left.expiry,
        pool_priority=left.pool_priority,
        content_hash=bd.content_hash(b"forged"),
        source_path=left.source_path,
    )
    with pytest.raises(bd.DirectiveRefusal) as exc:
        bd.assert_byte_identical(left, right)
    assert exc.value.token == "burn_directive_hash_mismatch", (
        "content-hash equality: diverging hashes across callers must refuse"
    )


# ---------------------------------------------------------------------------
# CLI resolve / echo path
# ---------------------------------------------------------------------------


def test_cli_echo_active_is_byte_identical_to_source(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    source = _write_directive(directory / "override.json")
    proc = _run(["echo", "--dir", str(directory), "--now", NOW_ISO])
    assert proc.returncode == 0
    assert proc.stdout == source, (
        "echo path: stdout bytes must equal the source file"
    )


def test_cli_echo_none_prints_the_none_token(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    proc = _run(["echo", "--dir", str(directory), "--now", NOW_ISO])
    assert proc.returncode == 0
    assert proc.stdout == bd.NONE_ECHO, (
        "resolves-to-none: CLI echo of an empty directory is the none token"
    )
    assert proc.stdout != b""


def test_cli_snapshot_writes_receipts_and_echoes_source(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    source = _write_directive(directory / "override.json")
    receipt = tmp_path / "gh-state"
    proc = _run(
        [
            "snapshot",
            "--dir",
            str(directory),
            "--now",
            NOW_ISO,
            "--receipt",
            str(receipt),
        ]
    )
    assert proc.returncode == 0
    assert proc.stdout == source
    assert (receipt / bd.BYTES_NAME).read_bytes() == source
    meta = json.loads((receipt / bd.META_NAME).read_text(encoding="utf-8"))
    assert meta["status"] == "active"
    assert meta["author"] == "andrew"
    assert meta["reason"] == "quota_window"
    assert meta["expiry"] == BOUNDARY
    assert meta["pool_priority"] == "grok"
    assert meta["content_hash"] == bd.content_hash(source)
    verify = _run(["verify", "--receipt", str(receipt)])
    assert verify.returncode == 0
    assert verify.stdout == source


def test_cli_resolve_none_meta_is_explicit(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    proc = _run(["resolve", "--dir", str(directory), "--now", NOW_ISO])
    assert proc.returncode == 0
    meta = json.loads(proc.stdout.decode("utf-8"))
    assert meta == {"status": "none"}
    assert meta["status"] != ""


def test_unknown_reason_is_invalid(tmp_path):
    directory = tmp_path / "directives"
    directory.mkdir()
    _write_directive(directory / "override.json", reason="not-a-type")
    with pytest.raises(bd.DirectiveRefusal) as exc:
        bd.resolve_directives(directory, NOW)
    assert exc.value.token == "burn_directive_invalid"
