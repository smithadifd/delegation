from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

import pytest

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))

from sot_events import validator as validator_module  # noqa: E402
from sot_events.validator import EventInvalid, validate_event, validate_history  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "sot_events"
VALIDATOR = LIB / "sot_events" / "validator.py"
HISTORY_INVALID = sorted((FIXTURES / "history_invalid").glob("*.json"))
INVALID = sorted((FIXTURES / "invalid").glob("*.json"))
CREDENTIAL = FIXTURES / "invalid" / "forbidden-credential-event.json"


def _invalid_text(fixture: Path) -> str:
    """The fixture's text. The credential fixture holds a marker, and its
    made-up token is built here, so no tracked file spells one."""
    text = fixture.read_text()
    if fixture == CREDENTIAL:
        assert text.count("MADE-UP-TOKEN") == 1
        text = text.replace("MADE-UP-TOKEN", "gh" + "p_" + "x" * 36)
    return text


@pytest.mark.parametrize("fixture", sorted((FIXTURES / "valid").glob("*.json")), ids=lambda path: path.stem)
def test_valid_fixture_is_accepted(fixture: Path) -> None:
    validate_event(json.loads(fixture.read_text()))


@pytest.mark.parametrize("fixture", INVALID, ids=lambda path: path.stem)
def test_invalid_fixture_is_refused_by_filename(fixture: Path) -> None:
    expected = fixture.stem.split("-event", 1)[0]
    with pytest.raises(EventInvalid) as excinfo:
        validate_event(json.loads(_invalid_text(fixture)))
    assert excinfo.value.reason == expected


@pytest.mark.parametrize("fixture", HISTORY_INVALID, ids=lambda path: path.stem)
def test_invalid_history_fixture_is_refused_by_filename(fixture: Path) -> None:
    expected = "supersession-mismatch" if fixture.stem.startswith("supersession-mismatch") else "render-owner-invalid"
    with pytest.raises(EventInvalid) as excinfo:
        validate_history(json.loads(fixture.read_text()))
    assert excinfo.value.reason == expected


def _valid_event() -> dict:
    return json.loads((FIXTURES / "valid" / "queue-opened.json").read_text())


def _successor(event: dict, offset_ms: int = 1) -> dict:
    successor = deepcopy(event)
    millis = 1_759_594_456_749 + offset_ms
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    prefix = ""
    value = millis
    for _ in range(10):
        prefix = alphabet[value % 32] + prefix
        value //= 32
    successor["event_id"] = prefix + ("0" * 16)
    successor["recorded_at"] = (
        datetime.fromtimestamp(millis / 1000, tz=timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    successor["supersedes"] = [event["event_id"]]
    successor["payload"]["correction_reason"] = "corrected"
    return successor


def test_history_accepts_one_linear_replacement() -> None:
    initial = _valid_event()
    validate_history([initial, _successor(initial)])


def test_history_refuses_duplicate_event_id() -> None:
    initial = _valid_event()
    with pytest.raises(EventInvalid, match="duplicate-event-id"):
        validate_history([initial, deepcopy(initial)])


def test_history_refuses_missing_supersedes_target() -> None:
    event = _valid_event()
    event["supersedes"] = ["01K6R0DG9DESGNEXAMP0000001"]
    event["payload"]["correction_reason"] = "corrected"
    with pytest.raises(EventInvalid, match="missing-supersedes-target"):
        validate_history([event])


def test_history_refuses_changed_render_coordinates() -> None:
    initial = _valid_event()
    successor = _successor(initial)
    successor["payload"]["render_segments"][0]["position_key"] = "pos:20/1"
    with pytest.raises(EventInvalid, match="supersession-mismatch"):
        validate_history([initial, successor])


def test_history_refuses_supersession_cycle() -> None:
    initial = _valid_event()
    successor = _successor(initial)
    initial["supersedes"] = [successor["event_id"]]
    initial["payload"]["correction_reason"] = "corrected"
    with pytest.raises(EventInvalid, match="supersession-cycle"):
        validate_history([initial, successor])


def test_history_refuses_multiple_terminals_for_one_identity() -> None:
    initial = _valid_event()
    other = _successor(initial)
    other["supersedes"] = []
    other["payload"]["correction_reason"] = None
    with pytest.raises(EventInvalid, match="terminal-count"):
        validate_history([initial, other])


def test_history_refuses_missing_render_owner() -> None:
    event = _valid_event()
    event["payload"]["render_segments"] = []
    event["payload"]["render_owner_identity"] = "prose:missing"
    with pytest.raises(EventInvalid, match="render-owner-invalid"):
        validate_history([event])


def test_cli_accepts_all_valid_files_without_modifying_them() -> None:
    fixtures = sorted((FIXTURES / "valid").glob("*.json"))
    before = [fixture.read_bytes() for fixture in fixtures]
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), *map(str, fixtures)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""
    assert [fixture.read_bytes() for fixture in fixtures] == before


def test_cli_reports_each_invalid_filename_and_reason_without_suspect_value(tmp_path: Path) -> None:
    fixture = tmp_path / CREDENTIAL.name
    fixture.write_text(_invalid_text(CREDENTIAL))
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(fixture)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"{fixture}: forbidden-credential\n"
    assert "ghp_" not in result.stderr


def test_cli_refuses_invalid_utf8(tmp_path: Path) -> None:
    fixture = tmp_path / "invalid.json"
    fixture.write_bytes(b"\xff")
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(fixture)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stderr == f"{fixture}: invalid-json\n"


def test_cli_refuses_duplicate_object_keys(tmp_path: Path) -> None:
    fixture = tmp_path / "duplicate.json"
    fixture.write_text('{"schema_version":1,"schema_version":1}')
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(fixture)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stderr == f"{fixture}: unknown-key\n"


def test_cli_refuses_files_over_size_limit(tmp_path: Path) -> None:
    fixture = tmp_path / "large.json"
    fixture.write_bytes(b" " * 262_145)
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(fixture)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stderr == f"{fixture}: file-too-large\n"


def test_cli_without_files_is_usage_error() -> None:
    result = subprocess.run(
        [sys.executable, str(VALIDATOR)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith("usage: validator.py")


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / "valid" / f"{name}.json").read_text())


def _assert_refused(event: dict, reason: str) -> None:
    with pytest.raises(EventInvalid) as excinfo:
        validate_event(event)
    assert excinfo.value.reason == reason


@pytest.mark.parametrize(
    ("case", "effective_at", "backdated_reason", "future_effective_reason"),
    [
        ("earlier-without-reason", "2025-10-04T16:20:56.748Z", None, None),
        ("backdated-reason-without-earlier-time", None, "historical correction", None),
        ("later-without-reason", "2025-10-04T16:20:56.750Z", None, None),
        ("future-reason-without-later-time", None, None, "scheduled"),
    ],
)
def test_temporal_fixture_is_refused(
    case: str,
    effective_at: str | None,
    backdated_reason: str | None,
    future_effective_reason: str | None,
) -> None:
    event = _valid_event()
    event["effective_at"] = effective_at
    event["payload"]["backdated_reason"] = backdated_reason
    event["payload"]["future_effective_reason"] = future_effective_reason
    _assert_refused(event, "invalid-temporal")


def test_noncanonical_base64_fixture_is_refused() -> None:
    event = _valid_event()
    event["payload"]["render_segments"][0]["utf8_base64"] = "Zh=="
    _assert_refused(event, "invalid-render-segment")


def test_noncanonical_base64_keeps_first_specific_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event = _valid_event()
    event["payload"]["render_segments"][0]["utf8_base64"] = "Zh=="
    refusals = 0

    def fail(reason: str) -> None:
        nonlocal refusals
        refusals += 1
        raise EventInvalid(reason if refusals == 1 else "bad-type")

    monkeypatch.setattr(validator_module, "_fail", fail)
    _assert_refused(event, "invalid-render-segment")


def test_duplicate_segment_key_fixture_is_refused() -> None:
    event = _valid_event()
    duplicate = deepcopy(event["payload"]["render_segments"][0])
    duplicate["position_key"] = "pos:11/1"
    event["payload"]["render_segments"].append(duplicate)
    _assert_refused(event, "invalid-render-segment")


def test_duplicate_position_key_fixture_is_refused() -> None:
    event = _valid_event()
    duplicate = deepcopy(event["payload"]["render_segments"][0])
    duplicate["segment_key"] = "seg:other"
    event["payload"]["render_segments"].append(duplicate)
    _assert_refused(event, "invalid-render-segment")


def test_authority_provenance_type_fixture_is_refused() -> None:
    event = _valid_event()
    event["actor"]["authority"] = "andrew"
    _assert_refused(event, "invalid-provenance")


def test_election_provenance_mismatch_fixture_is_refused() -> None:
    event = _fixture("election-recorded")
    event["payload"]["provenance"]["elected_label"] = "B"
    _assert_refused(event, "invalid-provenance")


def test_confirmed_charter_without_owner_provenance_fixture_is_refused() -> None:
    event = _fixture("row-chartered")
    event["payload"]["fields"]["intent"] = "CONFIRMED"
    _assert_refused(event, "invalid-provenance")


def test_git_import_without_complete_source_ref_fixture_is_refused() -> None:
    event = _valid_event()
    event["payload"]["provenance"]["type"] = "git_import"
    event["source_refs"] = [{
        "git_sha": "a" * 40,
        "path": None,
        "start_line": None,
        "end_line": None,
        "start_byte": None,
        "end_byte": None,
        "pr": None,
    }]
    _assert_refused(event, "invalid-provenance")

@pytest.mark.parametrize(
    ("path", "reason"),
    [
        pytest.param("/absolute.md", "forbidden-credential", id="absolute"),
        pytest.param("~/private.md", "invalid-source-ref", id="home-relative"),
    ],
)
def test_unsafe_source_path_fixture_is_refused(path: str, reason: str) -> None:
    event = _valid_event()
    event["source_refs"] = [{
        "git_sha": None,
        "path": path,
        "start_line": None,
        "end_line": None,
        "start_byte": None,
        "end_byte": None,
        "pr": None,
    }]
    _assert_refused(event, reason)


def test_reversed_source_range_fixture_is_refused() -> None:
    event = _valid_event()
    event["source_refs"] = [{
        "git_sha": None,
        "path": "topics/example.md",
        "start_line": 2,
        "end_line": 1,
        "start_byte": None,
        "end_byte": None,
        "pr": None,
    }]
    _assert_refused(event, "invalid-source-ref")


def _tombstone(event: dict) -> dict:
    value = deepcopy(event)
    value["payload"].update(
        fields=None,
        render_segments=[],
        render_owner_identity=None,
        correction_reason=None,
        tombstone=True,
        reason="removed",
    )
    return value


def test_row_chartered_tombstone_is_accepted() -> None:
    validate_event(_fixture("row-chartered-tombstone"))



def _retimed(event: dict, offset_ms: int) -> dict:
    value = _successor(event, offset_ms)
    value["supersedes"] = []
    value["payload"]["correction_reason"] = None
    return value

def test_election_recorded_tombstone_is_accepted() -> None:
    validate_event(_fixture("election-recorded-tombstone"))


def test_out_of_range_ulid_fixture_is_refused() -> None:
    event = _valid_event()
    event["event_id"] = "7ZZZZZZZZZ0000000000000000"
    _assert_refused(event, "invalid-ulid")


def test_tombstone_with_render_segments_fixture_is_refused() -> None:
    event = _tombstone(_valid_event())
    segment = deepcopy(_valid_event()["payload"]["render_segments"][0])
    segment["utf8_base64"] = ""
    event["payload"]["render_segments"] = [segment]
    _assert_refused(event, "invalid-supersession")


def test_supersession_without_correction_reason_fixture_is_refused() -> None:
    event = _valid_event()
    event["supersedes"] = ["01K6R0DG9DESGNEXAMP0000001"]
    _assert_refused(event, "invalid-supersession")


def test_other_document_key_fixture_is_refused() -> None:
    event = _valid_event()
    event["subject"]["document_key"] = "other"
    _assert_refused(event, "invalid-identity")


def test_duplicate_array_item_fixture_is_refused() -> None:
    event = _valid_event()
    event["caused_by"] = [event["event_id"], event["event_id"]]
    _assert_refused(event, "bad-type")


def _tombstone_successor(target: dict, kind: str) -> dict:
    successor = _tombstone(_fixture("election-recorded" if kind == "election.recorded" else "queue-opened"))
    successor["kind"] = kind
    successor["event_id"] = "01K6R0DG9E0000000000000000"
    successor["recorded_at"] = "2025-10-04T16:20:56.750Z"
    successor["subject"] = deepcopy(target["subject"])
    successor["supersedes"] = [target["event_id"]]
    return successor


def test_history_accepts_live_event_replaced_by_tombstone() -> None:
    target = _valid_event()
    validate_history([target, _tombstone_successor(target, target["kind"])])


def test_supersession_kind_mismatch_fixture_is_refused() -> None:
    target = _valid_event()
    successor = _tombstone_successor(target, "election.recorded")
    with pytest.raises(EventInvalid, match="supersession-mismatch"):
        validate_history([target, successor])


def test_supersession_subject_mismatch_fixture_is_refused() -> None:
    target = _valid_event()
    successor = _tombstone_successor(target, "queue.opened")
    successor["subject"]["identity_key"] = "queue:OTHER"
    with pytest.raises(EventInvalid, match="supersession-mismatch"):
        validate_history([target, successor])


def test_supersession_render_owner_mismatch_fixture_is_refused() -> None:
    target = _valid_event()
    target["payload"]["render_segments"] = []
    target["payload"]["render_owner_identity"] = "prose:first"
    successor = _successor(target)
    successor["payload"]["render_owner_identity"] = "prose:second"
    with pytest.raises(EventInvalid, match="supersession-mismatch"):
        validate_history([target, successor])


def test_render_owner_cannot_be_self_fixture() -> None:
    event = _valid_event()
    event["payload"]["render_segments"] = []
    event["payload"]["render_owner_identity"] = event["subject"]["identity_key"]
    with pytest.raises(EventInvalid, match="render-owner-invalid"):
        validate_history([event])


def test_render_owner_cannot_be_tombstone_fixture() -> None:
    owner = _fixture("row-chartered-tombstone")
    event = _retimed(_valid_event(), 1)
    event["payload"]["render_segments"] = []
    event["payload"]["render_owner_identity"] = owner["subject"]["identity_key"]
    with pytest.raises(EventInvalid, match="render-owner-invalid"):
        validate_history([owner, event])


def test_render_owner_cannot_have_owner_fixture() -> None:
    root = _fixture("sot-prose-span")
    owner = _retimed(_valid_event(), 1)
    owner["payload"]["render_segments"] = []
    owner["payload"]["render_owner_identity"] = root["subject"]["identity_key"]
    event = _retimed(_fixture("row-chartered"), 2)
    event["payload"]["render_segments"] = []
    event["payload"]["render_owner_identity"] = owner["subject"]["identity_key"]
    with pytest.raises(EventInvalid, match="render-owner-invalid"):
        validate_history([root, owner, event])


def _mutate_cutover(case: str) -> dict:
    event = _fixture("authority-cutover")
    if case == "extracted":
        event["payload"]["extracted_ok"] = False
    elif case == "tombstone":
        event = _tombstone(event)
    elif case == "supersedes":
        event["supersedes"] = ["01K6R0DG9DESGNEXAMP0000001"]
        event["payload"]["correction_reason"] = "corrected"
    elif case == "segments":
        event["payload"]["render_segments"] = deepcopy(_valid_event()["payload"]["render_segments"])
    elif case == "owner":
        event["payload"]["render_owner_identity"] = "prose:owner"
    elif case == "effective":
        event["effective_at"] = None
    elif case == "actor":
        event["actor"]["authority"] = "tool"
    elif case == "provenance":
        event["payload"]["provenance"].update(
            type="andrew_quote",
            quote="Stack the boxes",
            instrument=None,
            elected_label=None,
            elected_description=None,
            question=None,
            date=None,
            rejected_labels=[],
        )
    return event


@pytest.mark.parametrize(
    "case",
    ["extracted", "tombstone", "supersedes", "segments", "owner", "effective", "actor", "provenance"],
)
def test_authority_cutover_rule_fixture_is_refused(case: str) -> None:
    _assert_refused(_mutate_cutover(case), "invalid-fields")


def test_cli_refuses_unreadable_file(tmp_path: Path) -> None:
    fixture = tmp_path / "missing.json"
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(fixture)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stderr == f"{fixture}: unreadable-file\n"


def test_cli_refuses_bom(tmp_path: Path) -> None:
    fixture = tmp_path / "bom.json"
    fixture.write_bytes(b"\xef\xbb\xbf{}")
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(fixture)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stderr == f"{fixture}: invalid-json\n"


def test_cli_names_unexpected_validation_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fixture = FIXTURES / "valid" / "queue-opened.json"

    def crash(_event: object) -> None:
        raise RuntimeError("internal detail")

    monkeypatch.setattr(validator_module, "validate_event", crash)
    assert validator_module.main([str(fixture)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{fixture}: internal-error\n"
