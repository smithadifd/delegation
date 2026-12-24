from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from uuid import NAMESPACE_DNS, uuid5

import pytest

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))

from sot_events import importer  # noqa: E402
from sot_events.projector import (  # noqa: E402
    GENERATOR,
    ProjectionRefused,
    project,
    verify_projection,
)
from sot_events.rebuilder import EventSet, load_event_set  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "sot_events"
LIVE_SOT_SLICE = FIXTURES / "live-wave-current-slice.md"
NOW = "2030-01-01T00:00:00.000Z"

BYTE_HAZARDS = (
    "# Current state\n\n"
    "## Queue AA — charted 2026-09-01\n\n"
    "Smart “quotes” and it’s here.\n"
    "NBSP between words.\n"
    "Trailing spaces   \n"
    "Windows line\r\n"
    "Final line without newline"
).encode("utf-8")
# Segments listed in the order the source presents them: title and section
# zero, pointer slots, an original-split archive part, standing sections, a
# second archive part, Queue DG with a contract, a session heading, and an
# opaque nonconforming ``ROLL DE-*`` heading.
INTERLEAVED = (
    "# Current state\n\nIntro.\n\n"
    "## 0. Pointers\n\n"
    "| Slot | Pointer |\n|---|---|\n| P | first |\n\n"
    "## Queue AF — charted 2026-08-01 (part 1)\n\n"
    "AF part one body.\n\n"
    "## 3. Standing section\n\nStanding text — kept.\n\n"
    "## Queue AF — charted 2026-08-01 (part 2)\n\n"
    "AF part two body.\n\n"
    "## Queue DG — charted 2026-09-20\n\n"
    "| # | Item |\n|---|---|\n| DG1 | one |\n\n"
    "```\ncontract: v3\n```\n\n"
    "## Session #411 — closed\n\nSession body.\n\n"
    "## ROLL DE-2 cut\n\nOpaque body  \r\n\n"
    "## Cuts\n\nLast words\n"
).encode("utf-8")


def _write_events(root: Path, events: list[dict]) -> Path:
    base = root / "ledger" / "events" / "v1"
    for event in events:
        directory = base / event["recorded_at"][:4] / event["recorded_at"][5:7]
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{event['event_id']}.json").write_text(
            json.dumps(event, indent=2, ensure_ascii=False) + "\n"
        )
    return base


def _imported_root(tmp_path: Path, source: bytes) -> Path:
    events = importer._events("1" * 40, source, 1_780_056_000)
    return _write_events(tmp_path, events)


def _ulid(millis: int) -> str:
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    prefix, value = "", millis
    for _ in range(10):
        prefix = alphabet[value % 32] + prefix
        value //= 32
    return prefix + "0" * 16


def _stamp(millis: int) -> str:
    return (
        datetime.fromtimestamp(millis / 1000, tz=timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _synth(
    millis: int,
    identity: str,
    text: str,
    position: str,
    *,
    key: str | None = None,
    kind: str = "sot.prose_span",
) -> dict:
    event = json.loads((FIXTURES / "valid" / "sot-prose-span.json").read_text())
    event["event_id"] = _ulid(millis)
    event["recorded_at"] = _stamp(millis)
    event["kind"] = kind
    span_id = str(uuid5(NAMESPACE_DNS, identity))
    event["subject"]["identity_key"] = f"prose:{span_id}"
    event["payload"]["fields"]["span_id"] = span_id
    segment = event["payload"]["render_segments"][0]
    segment["segment_key"] = key or f"seg:{identity.replace(':', '-')}"
    segment["position_key"] = position
    segment["utf8_base64"] = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return event


def _project(root: Path, at: str = NOW) -> bytes:
    return project(load_event_set(root), at)


def _body(artifact: bytes) -> bytes:
    return artifact.partition(b"\n")[2]


def _refusal(artifact: bytes, root: Path, now: str = NOW) -> str | None:
    try:
        verify_projection(artifact, root, now)
    except ProjectionRefused as exc:
        return exc.reason
    return None


def test_header_is_first_line_and_hashes_the_body(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    artifact = _project(root)
    header, newline, body = artifact.partition(b"\n")
    manifest = load_event_set(root).manifest_sha256
    assert newline == b"\n"
    assert header.decode("ascii") == (
        "<!-- sot-projection: event_schema=1"
        f" manifest_sha256={manifest} generator={GENERATOR}"
        f" evaluated_at={NOW} next_activation_at=none"
        f" body_sha256={hashlib.sha256(body).hexdigest()} -->"
    )


@pytest.mark.parametrize(
    "hazard",
    [
        pytest.param("“", id="smart-quote"),
        pytest.param(" ", id="nbsp"),
        pytest.param("\r\n", id="crlf"),
        pytest.param("  \n", id="trailing-space"),
    ],
)
def test_byte_hazard_survives_projection(tmp_path: Path, hazard: str) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    body = _body(_project(root))
    assert body == BYTE_HAZARDS
    assert hazard.encode("utf-8") in body


@pytest.mark.parametrize("final_newline", [True, False])
def test_final_newline_present_or_absent_is_preserved(
    tmp_path: Path, final_newline: bool
) -> None:
    source = BYTE_HAZARDS + (b"\n" if final_newline else b"")
    root = _imported_root(tmp_path, source)
    body = _body(_project(root))
    assert body == source
    assert body.endswith(b"\n") is final_newline


def test_segments_sort_by_position_not_by_event_id(tmp_path: Path) -> None:
    # The earlier event id carries the later position.
    events = [
        _synth(1_759_594_456_800, "late", "LATE\n", "pos:20/1"),
        _synth(1_759_594_456_900, "early", "EARLY\n", "pos:10/1"),
        _synth(1_759_594_457_000, "middle", "MIDDLE\n", "pos:31/3"),
    ]
    root = _write_events(tmp_path, events)
    assert _body(_project(root)) == b"EARLY\nMIDDLE\nLATE\n"


def test_positions_compare_as_exact_rationals(tmp_path: Path) -> None:
    # 1/3 < 333333333333333333/1000000000000000000 exactly; floats collide.
    events = [
        _synth(1_759_594_456_800, "a", "A", "pos:333333333333333333/1000000000000000000"),
        _synth(1_759_594_456_900, "b", "B", "pos:1/3"),
        _synth(1_759_594_457_000, "c", "C", "pos:-1/2"),
    ]
    root = _write_events(tmp_path, events)
    assert _body(_project(root)) == b"CAB"


def test_interleaved_sections_keep_source_order_and_bytes(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, INTERLEAVED)
    assert _body(_project(root)) == INTERLEAVED


def test_live_slice_projects_byte_identical(tmp_path: Path) -> None:
    source = LIVE_SOT_SLICE.read_bytes()
    root = _imported_root(tmp_path, source)
    assert _body(_project(root)) == source


def test_projection_is_deterministic(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, INTERLEAVED)
    assert _project(root) == _project(root)
    assert project(load_event_set(root), NOW) == project(load_event_set(root), NOW)


def test_cutover_event_is_excluded_from_the_body(tmp_path: Path) -> None:
    cutover = json.loads((FIXTURES / "valid" / "authority-cutover.json").read_text())
    cutover["recorded_at"] = "2020-01-01T00:00:00.000Z"
    cutover["payload"]["render_segments"] = [
        {
            "segment_key": "seg:cutover",
            "position_key": "pos:1/1",
            "role": "primary",
            "utf8_base64": base64.b64encode(b"CUTOVER\n").decode("ascii"),
        }
    ]
    event_set = load_event_set(_imported_root(tmp_path, BYTE_HAZARDS))
    with_cutover = EventSet(
        event_set.events + (cutover,),
        event_set.paths,
        event_set.content_hashes,
        event_set.manifest_sha256,
    )
    assert _body(project(with_cutover, NOW)) == BYTE_HAZARDS


def test_hand_edited_body_is_refused(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    artifact = _project(root)
    assert _refusal(artifact, root) is None
    edited = artifact.replace(b"Final line", b"Final lime")
    assert edited != artifact
    assert _refusal(edited, root) == "body-mismatch"
    assert _refusal(artifact[:-1], root) == "body-mismatch"


def test_hash_updated_body_edit_is_refused(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    artifact = _project(root)
    header, _, body = artifact.partition(b"\n")
    edited = body.replace(b"Final line", b"Final lime")
    assert edited != body
    old_hash = hashlib.sha256(body).hexdigest().encode()
    new_hash = hashlib.sha256(edited).hexdigest().encode()
    forged = header.replace(old_hash, new_hash) + b"\n" + edited
    assert forged != artifact
    assert _refusal(forged, root) == "body-mismatch"


@pytest.mark.parametrize(
    "field", ["evaluated_at=" + NOW, "next_activation_at=none"]
)
def test_non_ascii_freshness_is_refused_by_library_and_cli(
    tmp_path: Path, field: str
) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    artifact = _project(root)
    header, _, body = artifact.partition(b"\n")
    assert field.encode() in header
    bad = field.encode()[:-1] + b"\xc3\xa9"
    forged = header.replace(field.encode(), bad) + b"\n" + body
    assert _refusal(forged, root) == "malformed-freshness"
    path = tmp_path / "forged.md"
    path.write_bytes(forged)
    result = _cli("--verify", str(path), "--events", str(root), "--now", NOW)
    assert result.returncode == 1
    assert result.stderr == "REFUSED: malformed-freshness\n"
    assert "Traceback" not in result.stderr


def test_malformed_read_time_is_a_named_refusal(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    artifact = _project(root)
    assert _refusal(artifact, root, "yesterday") == "malformed-freshness"


def test_split_multibyte_segments_are_refused_per_segment(tmp_path: Path) -> None:
    halves = []
    for millis, name, raw, position in (
        (1_759_594_456_100, "left", b"\xc3", "pos:1/1"),
        (1_759_594_456_200, "right", b"\xa9", "pos:2/1"),
    ):
        event = _synth(millis, name, "x", position)
        event["payload"]["render_segments"][0]["utf8_base64"] = base64.b64encode(raw).decode("ascii")
        halves.append(event)
    assert (b"\xc3" + b"\xa9").decode("utf-8") == "\u00e9"
    # Built in memory: the loader's validator already rejects such events, so
    # this pins the projector's own per-segment check.
    event_set = EventSet(tuple(halves), ("a", "b"), ("0" * 64, "1" * 64), "2" * 64)
    with pytest.raises(ProjectionRefused) as refused:
        project(event_set, NOW)
    assert refused.value.reason == "invalid-utf8"


def test_header_refusals_are_distinct(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    artifact = _project(root)
    header, _, body = artifact.partition(b"\n")
    assert _refusal(body, root) == "missing-header"
    assert _refusal(header, root) == "missing-header"
    assert _refusal(header.replace(b" -->", b"") + b"\n" + body, root) == "malformed-header"
    assert _refusal(header.replace(b"event_schema=1", b"event_schema=2") + b"\n" + body, root) == "unsupported-event-schema"
    assert _refusal(header.replace(GENERATOR.encode(), b"sot_events.projector@0") + b"\n" + body, root) == "unsupported-generator"
    assert _refusal(header.replace(b"evaluated_at=" + NOW.encode(), b"evaluated_at=yesterday") + b"\n" + body, root) == "malformed-freshness"
    assert _refusal(header.replace(b"next_activation_at=none", b"next_activation_at=soon") + b"\n" + body, root) == "malformed-freshness"


def test_stale_manifest_is_refused(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    artifact = _project(root)
    _write_events(tmp_path, [_synth(1_759_594_456_800, "new", "NEW\n", "pos:99999/1")])
    assert _refusal(artifact, root) == "manifest-stale"


def test_invalid_event_log_is_refused(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    artifact = _project(root)
    next(root.rglob("*.json")).write_text("{not json")
    assert _refusal(artifact, root) == "event-log-invalid:invalid-json"


def _future_replacement(tmp_path: Path, activation_ms: int) -> tuple[Path, str]:
    original = _synth(1_759_594_456_800, "one", "OLD\n", "pos:10/1")
    successor = deepcopy(original)
    successor["event_id"] = _ulid(1_759_594_456_900)
    successor["recorded_at"] = _stamp(1_759_594_456_900)
    successor["effective_at"] = _stamp(activation_ms)
    successor["supersedes"] = [original["event_id"]]
    successor["payload"]["future_effective_reason"] = "scheduled"
    successor["payload"]["correction_reason"] = "scheduled replacement"
    successor["payload"]["render_segments"][0]["utf8_base64"] = base64.b64encode(
        b"NEW\n"
    ).decode("ascii")
    return _write_events(tmp_path, [original, successor]), _stamp(activation_ms)


def test_future_effective_replacement_is_excluded_before_activation(
    tmp_path: Path,
) -> None:
    activation = 1_893_456_000_000
    root, stamp = _future_replacement(tmp_path, activation)
    before = _project(root, "2029-01-01T00:00:00.000Z")
    after = _project(root, "2030-01-02T00:00:00.000Z")
    assert _body(before) == b"OLD\n"
    assert f"next_activation_at={stamp}".encode() in before.partition(b"\n")[0]
    assert _body(after) == b"NEW\n"
    assert b"next_activation_at=none" in after.partition(b"\n")[0]


def test_expired_next_activation_is_refused_even_with_unchanged_bytes(
    tmp_path: Path,
) -> None:
    root, stamp = _future_replacement(tmp_path, 1_893_456_000_000)
    artifact = _project(root, "2029-01-01T00:00:00.000Z")
    assert _refusal(artifact, root, "2029-06-01T00:00:00.000Z") is None
    assert _refusal(artifact, root, stamp) == "freshness-expired"
    assert _refusal(artifact, root, "2031-01-01T00:00:00.000Z") == "freshness-expired"


def test_tampered_next_activation_is_refused(tmp_path: Path) -> None:
    root, stamp = _future_replacement(tmp_path, 1_893_456_000_000)
    artifact = _project(root, "2029-01-01T00:00:00.000Z")
    forged = artifact.replace(
        f"next_activation_at={stamp}".encode(), b"next_activation_at=none", 1
    )
    assert forged != artifact
    assert _refusal(forged, root, "2031-01-01T00:00:00.000Z") == "next-activation-mismatch"


def test_none_next_activation_stays_admissible_as_time_advances(
    tmp_path: Path,
) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    artifact = _project(root, "2029-01-01T00:00:00.000Z")
    assert _refusal(artifact, root, "2029-01-01T00:00:00.000Z") is None
    assert _refusal(artifact, root, "2099-12-31T23:59:59.999Z") is None


def test_evaluation_time_after_read_time_is_refused(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    artifact = _project(root, "2029-01-01T00:00:00.000Z")
    assert _refusal(artifact, root, "2028-12-31T23:59:59.999Z") == "not-yet-effective"


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sot_events.projector", *args],
        cwd=LIB, capture_output=True, text=True, check=False,
    )


def test_cli_projects_and_verifies_and_refuses_one_byte_edit(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, INTERLEAVED)
    out = tmp_path / "out" / "projection.md"
    made = _cli("--events", str(root), "--out", str(out), "--evaluated-at", NOW)
    assert made.returncode == 0, made.stderr
    assert _body(out.read_bytes()) == INTERLEAVED
    ok = _cli("--verify", str(out), "--events", str(root), "--now", NOW)
    assert (ok.returncode, ok.stdout) == (0, "OK\n")
    data = bytearray(out.read_bytes())
    data[-3] ^= 0x01
    out.write_bytes(bytes(data))
    bad = _cli("--verify", str(out), "--events", str(root), "--now", NOW)
    assert bad.returncode == 1
    assert bad.stderr == "REFUSED: body-mismatch\n"
    assert "Traceback" not in bad.stderr


def test_cli_usage_errors_exit_two(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    assert _cli("--events", str(root)).returncode == 2
    both = _cli("--events", str(root), "--out", str(tmp_path / "a"), "--verify", str(tmp_path / "b"))
    assert both.returncode == 2
    assert _cli("--events", str(root), "--out", str(tmp_path / "a"), "--evaluated-at", "nope").returncode == 2


def test_projection_writes_only_to_caller_output_path(tmp_path: Path) -> None:
    root = _imported_root(tmp_path, BYTE_HAZARDS)
    before = set(tmp_path.rglob("*"))
    out = tmp_path / "caller-output" / "projection.md"
    result = _cli("--events", str(root), "--out", str(out), "--evaluated-at", NOW)
    assert result.returncode == 0, result.stderr
    added = set(tmp_path.rglob("*")) - before
    assert added == {out.parent, out}, f"unexpected paths written: {added}"
