from __future__ import annotations

import base64
import json
from pathlib import Path
import sys

import pytest

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))

from sot_events import importer, projector  # noqa: E402
from sot_events.shadow_read import ShadowParityError, read_sot  # noqa: E402

SHA = "1" * 40
SOURCE = b"# Current state\n\nPlain text A\n"


def _snapshot(tmp_path: Path, *, imported: bool) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    path = repo / "roadmaps" / "wave-current.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(SOURCE)
    if imported:
        for event in importer._events(SHA, SOURCE, 1_780_056_000):
            recorded = event["recorded_at"]
            target = (
                repo / "ledger" / "events" / "v1"
                / recorded[:4] / recorded[5:7] / f"{event['event_id']}.json"
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(event, ensure_ascii=False) + "\n")
    return path, repo


def _add_event(repo: Path, event: dict) -> None:
    recorded = event["recorded_at"]
    target = (
        repo / "ledger" / "events" / "v1"
        / recorded[:4] / recorded[5:7] / f"{event['event_id']}.json"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(event, ensure_ascii=False) + "\n")


def _fixture_event(name: str) -> dict:
    fixture = Path(__file__).parent / "fixtures" / "sot_events" / "valid" / name
    return json.loads(fixture.read_text())


def test_matching_import_returns_markdown_bytes(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=True)

    result = read_sot(path, repo=repo, sha=SHA)

    assert result == SOURCE
    assert result.shadow == "passed"


def test_one_byte_projection_divergence_raises(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=True)
    event_file, event, segment, rendered = next(
        (event_file, event, segment, rendered)
        for event_file in (repo / "ledger" / "events" / "v1").rglob("*.json")
        for event in [json.loads(event_file.read_text())]
        for segment in event["payload"]["render_segments"]
        for rendered in [base64.b64decode(segment["utf8_base64"])]
        if b"A" in rendered
    )
    segment["utf8_base64"] = base64.b64encode(rendered.replace(b"A", b"B", 1)).decode()
    event_file.write_text(json.dumps(event, ensure_ascii=False) + "\n")

    with pytest.raises(ShadowParityError, match="body-mismatch"):
        read_sot(path, repo=repo, sha=SHA)


def test_missing_import_returns_markdown_with_named_status(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=False)

    result = read_sot(path, repo=repo, sha=SHA)

    assert result == SOURCE
    assert result.shadow == "unavailable"


def test_different_sha_import_is_unavailable(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=True)

    try:
        result = read_sot(path, repo=repo, sha="2" * 40)
    except ShadowParityError as exc:
        pytest.fail(f"different-SHA import was treated as matching: {exc}")

    assert result == SOURCE
    assert result.shadow == "unavailable"


def test_event_directory_without_json_is_unavailable(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=False)
    event_root = repo / "ledger" / "events" / "v1"
    event_root.mkdir(parents=True)
    (event_root / "notes.txt").write_text("no events here\n")

    result = read_sot(path, repo=repo, sha=SHA)

    assert result == SOURCE
    assert result.shadow == "unavailable"


def test_foreign_producer_alongside_import_raises_mixed(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=True)
    event = _fixture_event("evidence-review.json")
    event["source_refs"] = [importer._source_ref(SHA, 0, 16, [0, 16, 17])]
    _add_event(repo, event)

    with pytest.raises(ShadowParityError, match="event-log-mixed"):
        read_sot(path, repo=repo, sha=SHA)


def test_empty_source_refs_alongside_import_raises_mixed(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=True)
    event = _fixture_event("evidence-review.json")
    event["producer"]["tool"] = "sot-events-importer"
    _add_event(repo, event)

    with pytest.raises(ShadowParityError, match="event-log-mixed"):
        read_sot(path, repo=repo, sha=SHA)


def test_different_sha_event_alongside_import_raises_mixed(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=True)
    event = _fixture_event("evidence-review.json")
    event["producer"]["tool"] = "sot-events-importer"
    event["source_refs"] = [importer._source_ref("2" * 40, 0, 16, [0, 16, 17])]
    _add_event(repo, event)

    with pytest.raises(ShadowParityError, match="event-log-mixed"):
        read_sot(path, repo=repo, sha=SHA)


def test_event_with_partially_matching_sha_refs_raises_mixed(tmp_path: Path) -> None:
    """One event carrying refs for both the requested SHA and a foreign SHA
    counts as mixed: the matching ref admits the import, the foreign ref must
    refuse it."""
    path, repo = _snapshot(tmp_path, imported=True)
    event_file = next((repo / "ledger" / "events" / "v1").rglob("*.json"))
    event = json.loads(event_file.read_text())
    foreign = dict(event["source_refs"][0])
    foreign["git_sha"] = "2" * 40
    event["source_refs"] = [event["source_refs"][0], foreign]
    event_file.write_text(json.dumps(event, ensure_ascii=False) + "\n")

    with pytest.raises(ShadowParityError, match="event-log-mixed"):
        read_sot(path, repo=repo, sha=SHA)


@pytest.mark.parametrize("error", [projector.ProjectionRefused, ValueError])
def test_projection_refusal_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    path, repo = _snapshot(tmp_path, imported=True)

    def refuse(*_args: object) -> bytes:
        raise error("refused")

    monkeypatch.setattr(projector, "project", refuse)
    with pytest.raises(ShadowParityError, match="projection-refused"):
        read_sot(path, repo=repo, sha=SHA)


def test_cutover_alone_does_not_count_as_matching_import(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=True)
    cutover = _fixture_event("authority-cutover.json")
    cutover["source_refs"][0]["git_sha"] = "2" * 40
    _add_event(repo, cutover)

    try:
        result = read_sot(path, repo=repo, sha="2" * 40)
    except ShadowParityError as exc:
        pytest.fail(f"cutover alone was treated as an import: {exc}")

    assert result == SOURCE
    assert result.shadow == "unavailable"


def test_cutover_does_not_mix_matching_import(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=True)
    _add_event(repo, _fixture_event("authority-cutover.json"))

    result = read_sot(path, repo=repo, sha=SHA)

    assert result == SOURCE
    assert result.shadow == "passed"


def test_invalid_present_import_raises_instead_of_falling_back(tmp_path: Path) -> None:
    path, repo = _snapshot(tmp_path, imported=True)
    event_file = next((repo / "ledger" / "events" / "v1").rglob("*.json"))
    event = json.loads(event_file.read_text())
    event["unknown"] = True
    event_file.write_text(json.dumps(event, ensure_ascii=False) + "\n")

    with pytest.raises(ShadowParityError, match="event-log-invalid:unknown-key"):
        read_sot(path, repo=repo, sha=SHA)
