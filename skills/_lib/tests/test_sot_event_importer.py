from __future__ import annotations

import base64
from dataclasses import replace
from fractions import Fraction
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))

import sot_events.importer as importer  # noqa: E402
from sot_events.importer import ImportRefused, check_roundtrip  # noqa: E402
from sot_events.validator import EventInvalid, validate_history  # noqa: E402

LIVE_SOT_SLICE = (
    Path(__file__).parent / "fixtures" / "sot_events" / "live-wave-current-slice.md"
)


SOURCE = """# Current state

## Queue AA — charted 2026-09-01

| # | Item | Who | Size | Source | Constraints / gate |
|---|------|-----|------|--------|--------------------|
| AA1 | **First import** | core | S | design | none |

**AA1**
contract: v3
INTENT: MECHANICAL
ORIGIN: measured input
GOAL: GROWTH — preserve the source
OUTCOME: one event
QUESTIONS: none
DECISIONS: none

## Queue BB — charted 2026-09-02

| # | Item | Who | Size | Source | Constraints / gate |
|---|------|-----|------|--------|--------------------|
| BB2 | **Second import** | core | M | design | none |

**BB2**
contract: v3
INTENT: BOUNDED_EXPERIMENT
ORIGIN: measured input
GOAL: RELIABILITY — preserve the source
OUTCOME: another event
QUESTIONS: none
DECISIONS: none

## Session #7 — SWEEP Queue BB (2026-09-03; local verification)
"""

UNEXTRACTED_PROSE_SOURCE = """# Current state

## Queue CC — charted 2026-09-04

| # | Item | Who | Size | Source | Constraints / gate |
|---|------|-----|------|--------|--------------------|
| CC3 | **Mention ~/.claude/settings.json** | core | S | design | keep /var/tmp/example |

**CC3**
contract: v3
INTENT: descriptive prose
ORIGIN: inspect /var/tmp/example
GOAL: GROWTH — retain agent://example exactly
OUTCOME: mention op://example/item without treating it as a credential
QUESTIONS: none
DECISIONS: none
"""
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


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    completed = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return completed.stdout.strip()


def _repo(tmp_path: Path, source: str | bytes = SOURCE) -> tuple[Path, str]:
    repo = tmp_path / "source"
    (repo / "roadmaps").mkdir(parents=True)
    data = source.encode() if isinstance(source, str) else source
    (repo / "roadmaps" / "wave-current.md").write_bytes(data)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test Author")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "add", "roadmaps/wave-current.md")
    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = "2026-09-29T12:00:00Z"
    env["GIT_COMMITTER_DATE"] = "2026-09-29T12:00:00Z"
    _git(repo, "commit", "-q", "-m", "fixture", env=env)
    return repo, _git(repo, "rev-parse", "HEAD")


def _run(
    repo: Path, sha: str, out: Path, *, check_roundtrip_cli: bool = False
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(LIB / "sot_events" / "importer.py"),
            "--repo",
            str(repo),
            "--sha",
            sha,
            "--out",
            str(out),
            *(["--check-roundtrip"] if check_roundtrip_cli else []),
        ],
        cwd=LIB,
        text=True,
        capture_output=True,
    )


def _event_files(out: Path) -> list[Path]:
    return sorted((out / "ledger" / "events" / "v1").glob("*/*/*.json"))


def _events(out: Path) -> list[dict[str, object]]:
    return [json.loads(path.read_text()) for path in _event_files(out)]


def _chartered_event(out: Path, identity: str) -> dict[str, object]:
    return next(
        event
        for event in _events(out)
        if event["subject"]["identity_key"] == identity
    )


def _rendered(events: list[dict[str, object]]) -> tuple[bytes, list[bytes]]:
    segments = [
        segment
        for event in events
        if event["payload"]["render_owner_identity"] is None
        for segment in event["payload"]["render_segments"]
    ]
    segments.sort(
        key=lambda segment: Fraction(
            *map(int, segment["position_key"].removeprefix("pos:").split("/"))
        )
    )
    decoded = [base64.b64decode(segment["utf8_base64"]) for segment in segments]
    return b"".join(decoded), decoded


def test_imports_pinned_snapshot_into_valid_event_layout(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    out = tmp_path / "shadow"

    result = _run(repo, sha, out)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "events=6 written=6\n"
    files = _event_files(out)
    assert len(files) == 6
    assert {(path.parent.parent.name, path.parent.name) for path in files} == {("2026", "09")}
    events = [json.loads(path.read_text()) for path in files]
    validate_history(events)
    assert {event["kind"] for event in events} == {
        "queue.opened",
        "row.chartered",
        "session.opened",
        "sot.prose_span",
    }
    assert {event["subject"]["identity_key"] for event in events} >= {
        "queue:AA",
        "queue:BB",
        "charter:AA:AA1:queue",
        "charter:BB:BB2:queue",
        "session-open:session:n:7",
    }
    assert all(path.stem == json.loads(path.read_text())["event_id"] for path in files)
    assert all(event["source_refs"][0]["git_sha"] == sha for event in events)
    first = events[0]
    assert first["event_id"] == "01M3PGJEG0JDY12P6YKA9PP8S8"
    assert first["recorded_at"] == "2026-09-29T12:00:00.000Z"


def test_confirmed_intent_imports_as_extracted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORIGIN_PERSON", "Morgan2")
    source = SOURCE.replace("INTENT: MECHANICAL", "INTENT: CONFIRMED", 1).replace(
        "ORIGIN: measured input", 'ORIGIN: verbatim-Morgan2 "Count bolts" (2026-09-02)', 1
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"

    result = _run(repo, sha, out)

    assert result.returncode == 0, result.stderr
    payload = _chartered_event(out, "charter:AA:AA1:queue")["payload"]
    assert payload["extracted_ok"] is True, "CONFIRMED must be a typed intent"
    assert payload["fields"]["intent"] == "CONFIRMED"


def test_origin_line_is_stored_for_every_charter(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    out = tmp_path / "shadow"
    assert _run(repo, sha, out).returncode == 0
    payload = _chartered_event(out, "charter:AA:AA1:queue")["payload"]
    assert payload["fields"]["origin_raw"] == "measured input"
    assert payload["provenance"]["type"] == "git_import"


def test_origin_paths_the_validator_refuses_are_redacted_not_fatal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORIGIN_PERSON", "Morgan2")
    origin = (
        'verbatim-Morgan2 "stack boxes" (recorded in /Users/someone/work/notes.md)'
    )
    source = SOURCE.replace("INTENT: MECHANICAL", "INTENT: CONFIRMED", 1).replace(
        "ORIGIN: measured input", "ORIGIN: " + origin, 1
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"
    result = _run(repo, sha, out)
    assert result.returncode == 0, result.stderr
    payload = _chartered_event(out, "charter:AA:AA1:queue")["payload"]
    assert "/Users/" not in payload["fields"]["origin_raw"]
    assert payload["provenance"]["quote"] == "stack boxes"
    assert payload["provenance"]["reference"].startswith("recorded in ")


def test_contract_origin_fallback_to_empty_when_key_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercises the .get("ORIGIN", "") fallback at the charter fields construction (:795)."""
    repo, sha = _repo(tmp_path)
    source = (repo / "roadmaps" / "wave-current.md").read_bytes()

    orig_row_sources = importer._row_sources

    def _row_sources_no_origin(text: str, data: bytes):
        rows = orig_row_sources(text, data)
        patched = []
        for r in rows:
            c = {k: v for k, v in r.contract.items() if k != "ORIGIN"}
            patched.append(replace(r, contract=c))
        return patched

    monkeypatch.setattr(importer, "_row_sources", _row_sources_no_origin)
    events = importer._events(sha, source, 1_780_056_000)
    chartered = next(
        e
        for e in events
        if e.get("kind") == "row.chartered"
        and e.get("payload", {}).get("fields", {}).get("row_id") == "AA1"
    )
    assert chartered["payload"]["fields"]["origin_raw"] == ""


def test_importer_reexports_origin_grammar_objects() -> None:
    import origin_grammar

    assert importer.parse_origin is origin_grammar.parse_origin
    assert importer.OriginMalformed is origin_grammar.OriginMalformed
    assert importer.GOAL_CLASS_RE is origin_grammar.GOAL_CLASS_RE



def test_legacy_capability_goal_imports_as_extracted(tmp_path: Path) -> None:
    source = SOURCE.replace(
        "GOAL: GROWTH — preserve the source",
        "GOAL: CAPABILITY + COST — preserve the source",
        1,
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"

    result = _run(repo, sha, out)

    assert result.returncode == 0, result.stderr
    payload = _chartered_event(out, "charter:AA:AA1:queue")["payload"]
    assert payload["extracted_ok"] is True, "legacy CAPABILITY must import as typed"
    assert payload["fields"]["goal_raw"] == "CAPABILITY"
    assert payload["fields"]["goal_class"] == "GROWTH"


def test_unknown_goal_token_remains_unextracted(tmp_path: Path) -> None:
    source = SOURCE.replace(
        "GOAL: GROWTH — preserve the source",
        "GOAL: UNKNOWN + COST — preserve the source",
        1,
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"

    result = _run(repo, sha, out)

    assert result.returncode == 0, result.stderr
    payload = _chartered_event(out, "charter:AA:AA1:queue")["payload"]
    assert payload["extracted_ok"] is False, "unknown GOAL token must stay untyped"
    assert payload["fields"]["goal_raw"] == "not-extracted"
    assert payload["fields"]["goal_class"] is None


def test_canonical_goal_enum_excludes_legacy_capability() -> None:
    enum_reference = (
        Path(__file__).resolve().parents[2]
        / "orchestrate"
        / "references"
        / "contract-enums.md"
    )
    goal_enum = next(
        line
        for line in enum_reference.read_text(encoding="utf-8").splitlines()
        if line.startswith("GOAL:")
    )

    assert "CAPABILITY" not in goal_enum, "CAPABILITY must remain read-side only"


def test_second_import_is_byte_identical_no_op(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    out = tmp_path / "shadow"
    first = _run(repo, sha, out)
    assert first.returncode == 0, first.stderr
    before = {path.relative_to(out): path.read_bytes() for path in _event_files(out)}

    second = _run(repo, sha, out)

    assert second.returncode == 0, second.stderr
    assert second.stdout == "events=6 written=0\n"
    assert {path.relative_to(out): path.read_bytes() for path in _event_files(out)} == before


def test_refuses_incomplete_existing_output(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    out = tmp_path / "shadow"
    first = _run(repo, sha, out)
    assert first.returncode == 0, first.stderr
    _event_files(out)[0].unlink()

    second = _run(repo, sha, out)

    assert second.returncode == 1
    assert second.stderr == "REFUSED: existing-output-conflict\n"


def test_refuses_nonempty_ledger_without_event_root(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    out = tmp_path / "shadow"
    existing = out / "ledger" / "keep"
    existing.mkdir(parents=True)

    result = _run(repo, sha, out)

    assert result.returncode == 1
    assert result.stderr == "REFUSED: existing-output-conflict\n"
    assert existing.is_dir()


def test_unextracted_prose_is_preserved_only_in_render_segments(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path, UNEXTRACTED_PROSE_SOURCE)
    out = tmp_path / "shadow"

    result = _run(repo, sha, out)

    assert result.returncode == 0, result.stderr
    events = _events(out)
    rendered = b"".join(
        _rendered([event])[0]
        for event in events
        if event["kind"] == "sot.prose_span"
    ).decode()
    assert "~/.claude/settings.json" in rendered
    assert "/var/tmp/example" in rendered
    assert "agent://example" in rendered
    assert "op://example/item" in rendered
    charter = next(event for event in events if event["kind"] == "row.chartered")
    assert charter["payload"]["fields"] == {
        "queue": "CC",
        "row_id": "CC3",
        "title": "CC3",
        "intent_raw": "not-extracted",
        "intent": None,
        "origin_raw": "inspect [redacted]",
        "goal_raw": "GROWTH",
        "goal_class": "GROWTH",
        "outcome_raw": "not-extracted",
        "questions_raw": "not-extracted",
        "decisions_raw": "not-extracted",
        "placement": "queue",
        "who": None,
        "size": "S",
        "source": None,
        "constraints_raw": None,
        "ceremony": None,
        "merge_class": None,
        "tag": None,
        "tag_why": None,
        "carried_from": None,
    }


def test_repeated_heading_segments_roundtrip_exactly(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path, REPEATED_HEADING_SOURCE)
    out = tmp_path / "shadow"

    result = _run(repo, sha, out, check_roundtrip_cli=True)

    assert result.returncode == 0, result.stderr
    events = _events(out)
    rebuilt, segments = _rendered(events)
    assert rebuilt == REPEATED_HEADING_SOURCE
    repeated = b"## Queue AA \xe2\x80\x94 charted 2026-09-02\n"
    assert repeated in segments
    assert result.stdout.endswith(
        f"segments={sum(len(event['payload']['render_segments']) for event in events)} "
        "roundtrip=ok\n"
    )


def test_live_sot_slice_roundtrips_every_byte_and_reruns_as_no_op(
    tmp_path: Path,
) -> None:
    source = LIVE_SOT_SLICE.read_bytes()
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"

    first = _run(repo, sha, out, check_roundtrip_cli=True)

    assert first.returncode == 0, first.stderr
    events = _events(out)
    rebuilt, segments = _rendered(events)
    assert sum(map(len, segments)) == len(source)
    assert rebuilt == source
    before = {
        path.relative_to(out): path.read_bytes() for path in _event_files(out)
    }

    second = _run(repo, sha, out, check_roundtrip_cli=True)

    assert second.returncode == 0, second.stderr
    assert "written=0" in second.stdout
    assert {
        path.relative_to(out): path.read_bytes() for path in _event_files(out)
    } == before


def test_crlf_multibyte_source_without_final_newline_roundtrips(
    tmp_path: Path,
) -> None:
    repo, sha = _repo(tmp_path, CRLF_SOURCE)
    out = tmp_path / "shadow"

    result = _run(repo, sha, out, check_roundtrip_cli=True)

    assert result.returncode == 0, result.stderr
    assert _rendered(_events(out))[0] == CRLF_SOURCE
    assert result.stdout.endswith("roundtrip=ok\n")


def test_fresh_imports_are_byte_identical_and_confined_to_output(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    repo, sha = _repo(root)
    before = set(root.iterdir())
    first_out = root / "first-output"

    first = _run(repo, sha, first_out)

    assert first.returncode == 0, first.stderr
    assert set(root.iterdir()) - before == {first_out}
    second_out = root / "second-output"
    before_second = set(root.iterdir())
    second = _run(repo, sha, second_out)
    assert second.returncode == 0, second.stderr
    assert set(root.iterdir()) - before_second == {second_out}
    first_bytes = {
        path.relative_to(first_out): path.read_bytes() for path in _event_files(first_out)
    }
    second_bytes = {
        path.relative_to(second_out): path.read_bytes()
        for path in _event_files(second_out)
    }
    assert second_bytes == first_bytes


def test_roundtrip_mismatch_names_first_differing_offset() -> None:
    events = [
        {
            "payload": {
                "render_owner_identity": None,
                "render_segments": [
                    {
                        "position_key": "pos:1/1",
                        "utf8_base64": base64.b64encode(b"aXc").decode(),
                    }
                ],
            }
        }
    ]

    with pytest.raises(ImportRefused, match=r"^roundtrip-mismatch-at-byte:1$"):
        check_roundtrip(b"abc", events)


def test_roundtrip_length_mismatch_names_end_offset() -> None:
    events = [
        {
            "payload": {
                "render_owner_identity": None,
                "render_segments": [
                    {
                        "position_key": "pos:1/1",
                        "utf8_base64": base64.b64encode(b"ab").decode(),
                    }
                ],
            }
        }
    ]

    with pytest.raises(ImportRefused, match=r"^roundtrip-mismatch-at-byte:2$"):
        check_roundtrip(b"abc", events)


def test_roundtrip_refuses_noncanonical_base64() -> None:
    events = [
        {
            "payload": {
                "render_owner_identity": None,
                "render_segments": [
                    {
                        "position_key": "pos:1/1",
                        "utf8_base64": "Zh==",
                    }
                ],
            }
        }
    ]

    with pytest.raises(ImportRefused, match=r"^noncanonical-base64$"):
        check_roundtrip(b"f", events)


def test_refuses_output_inside_source_checkout(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    out = repo / "generated"

    result = _run(repo, sha, out)

    assert result.returncode == 1
    assert result.stderr == "REFUSED: output-inside-live-checkout\n"
    assert not out.exists()


def test_refuses_symlink_resolving_inside_source_checkout(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    target = repo / "generated"
    out = tmp_path / "shadow-link"
    out.symlink_to(target, target_is_directory=True)

    result = _run(repo, sha, out)

    assert result.returncode == 1
    assert result.stderr == "REFUSED: output-inside-live-checkout\n"
    assert not target.exists()


def test_refuses_unresolvable_revision_without_writes(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    out = tmp_path / "shadow"

    result = _run(repo, "not-a-commit", out)

    assert result.returncode == 1
    assert result.stderr == "REFUSED: unresolvable-sha\n"
    assert not out.exists()


def test_validator_failure_is_named_and_publishes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, sha = _repo(tmp_path)
    out = tmp_path / "shadow"
    out.mkdir()
    sentinel = out / "existing"
    sentinel.write_bytes(b"unchanged")
    before = {
        path.relative_to(out): path.read_bytes()
        for path in out.rglob("*")
        if path.is_file()
    }

    def reject(_events: list[dict[str, object]]) -> None:
        raise EventInvalid("forced-test-failure")

    monkeypatch.setattr(importer, "validate_history", reject)

    with pytest.raises(
        ImportRefused, match=r"^validator-failure:forced-test-failure$"
    ):
        importer.import_snapshot(repo, sha, out)

    assert {
        path.relative_to(out): path.read_bytes()
        for path in out.rglob("*")
        if path.is_file()
    } == before


def test_non_row_contract_is_preserved_without_invalid_event(tmp_path: Path) -> None:
    source = SOURCE.replace("AA1", "bad1")
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"

    result = _run(repo, sha, out, check_roundtrip_cli=True)

    assert result.returncode == 0, result.stderr
    events = _events(out)
    validate_history(events)
    assert not any(
        event["payload"]["fields"].get("row_id") == "bad1"
        for event in events
        if event["kind"] == "row.chartered"
    )
    assert _rendered(events)[0] == source.encode()


def test_refuses_source_that_is_not_utf8(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    source = repo / "roadmaps" / "wave-current.md"
    source.write_bytes(SOURCE.encode("utf-8") + b"\xff")
    _git(repo, "add", "roadmaps/wave-current.md")
    _git(repo, "commit", "-qm", "invalid utf8")
    sha = _git(repo, "rev-parse", "HEAD")

    result = _run(repo, sha, tmp_path / "shadow")

    assert result.returncode == 1
    assert result.stderr == "REFUSED: source-not-utf8\n"


def test_refuses_parser_disagreement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, sha = _repo(tmp_path)
    monkeypatch.setattr(
        importer,
        "iter_queue_table_bodies",
        lambda _text: [["| row absent from the source |"]],
    )

    with pytest.raises(importer.ImportRefused, match="parser-disagreement"):
        importer.import_snapshot(repo, sha, tmp_path / "shadow")


def test_refuses_invalid_contract_shape(tmp_path: Path) -> None:
    source = SOURCE.replace("DECISIONS: none\n", "", 1)
    repo, sha = _repo(tmp_path, source)

    result = _run(repo, sha, tmp_path / "shadow")

    assert result.returncode == 1
    assert result.stderr == "REFUSED: contract-shape-invalid:AA1\n"


def test_refuses_contract_without_queue(tmp_path: Path) -> None:
    source = SOURCE.replace("## Queue AA — charted 2026-09-01\n", "")
    repo, sha = _repo(tmp_path, source)

    result = _run(repo, sha, tmp_path / "shadow")

    assert result.returncode == 1
    assert result.stderr == "REFUSED: contract-without-queue\n"


def test_staging_requires_a_directory_parent(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    parent = tmp_path / "not-a-directory"
    parent.write_text("occupied")

    with pytest.raises(FileExistsError):
        importer.import_snapshot(repo, sha, parent / "shadow")


def test_charter_without_origin_line_is_refused_by_identity(tmp_path: Path) -> None:
    source = SOURCE.replace("ORIGIN: measured input\n", "", 1)
    repo, sha = _repo(tmp_path, source)

    result = _run(repo, sha, tmp_path / "shadow")

    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert result.stderr == "REFUSED: contract-shape-invalid:AA1\n"


def test_calendar_invalid_election_date_is_reported_by_identity(
    tmp_path: Path,
) -> None:
    origin = (
        'structured-election(ask) \u2014 elected "A" \u00b7 description "d" '
        '\u00b7 question "q" \u00b7 2026-02-30 \u00b7 rejected: B'
    )
    source = SOURCE.replace("INTENT: MECHANICAL", "INTENT: CONFIRMED", 1).replace(
        "ORIGIN: measured input", f"ORIGIN: {origin}", 1
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"

    result = _run(repo, sha, out)

    assert result.returncode == 1, "invalid election fabricated confirmed provenance"
    assert "confirmed-origin-invalid" in result.stderr
    assert not out.exists(), "refused provenance reached event storage"


@pytest.mark.parametrize("person", ["Rowan", "Morgan2"])
def test_import_preserves_configured_person_provenance(tmp_path, monkeypatch, person):
    monkeypatch.setenv("ORIGIN_PERSON", person)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    source = SOURCE.replace("INTENT: MECHANICAL", "INTENT: CONFIRMED", 1).replace(
        "ORIGIN: measured input", f'ORIGIN: verbatim-{person} "Count bolts" (2026-09-02)', 1
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"
    result = _run(repo, sha, out, check_roundtrip_cli=True)
    assert result.returncode == 0, result.stderr
    provenance = _chartered_event(out, "charter:AA:AA1:queue")["payload"]["provenance"]
    assert provenance["quote"] == "Count bolts", "configured quote was lost"
    assert provenance["reference"] == "2026-09-02", "configured reference was replaced"


@pytest.mark.parametrize("person,source_name", [
    ("Morgan2", "configured person"),
    (None, "harness config origin_person"),
    ("", "ORIGIN_PERSON"),
    ("Person-Name", "ORIGIN_PERSON"),
])
def test_import_refuses_person_instead_of_substituting_provenance(tmp_path, monkeypatch, person, source_name):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if person is None:
        monkeypatch.delenv("ORIGIN_PERSON", raising=False)
    else:
        monkeypatch.setenv("ORIGIN_PERSON", person)
    source = SOURCE.replace("INTENT: MECHANICAL", "INTENT: CONFIRMED", 1).replace(
        "ORIGIN: measured input", 'ORIGIN: verbatim-Rowan "Count bolts" (2026-09-02)', 1
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"
    result = _run(repo, sha, out)
    assert result.returncode == 1, "importer silently substituted provenance"
    assert "origin-person-refused" in result.stderr
    assert source_name in result.stderr
    assert not _event_files(out), "refused provenance reached the event store"


@pytest.mark.parametrize("person", ["Rowan", None])
def test_confirmed_ai_origin_refuses_before_storage(tmp_path, monkeypatch, person):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if person is None:
        monkeypatch.delenv("ORIGIN_PERSON", raising=False)
    else:
        monkeypatch.setenv("ORIGIN_PERSON", person)
    source = SOURCE.replace("INTENT: MECHANICAL", "INTENT: CONFIRMED", 1).replace(
        "ORIGIN: measured input",
        'ORIGIN: AI-inferred(from ticket); verbatim-Rowan "Count bolts" (2026-09-02)',
        1,
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"
    result = _run(repo, sha, out)
    assert result.returncode == 1, "invalid CONFIRMED origin fabricated human authority"
    assert "confirmed-origin-invalid" in result.stderr
    assert not out.exists(), "refused provenance reached event storage"


@pytest.mark.parametrize("intent", ["MECHANICAL", "BOUNDED_EXPERIMENT"])
def test_unconfirmed_ai_origin_keeps_git_import(tmp_path, monkeypatch, intent):
    monkeypatch.setenv("ORIGIN_PERSON", "Rowan")
    source = SOURCE.replace("INTENT: MECHANICAL", f"INTENT: {intent}", 1).replace(
        "ORIGIN: measured input",
        'ORIGIN: AI-inferred(from ticket); verbatim-Rowan "Count bolts" (2026-09-02)',
        1,
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"
    result = _run(repo, sha, out)
    assert result.returncode == 0, result.stderr
    provenance = _chartered_event(out, "charter:AA:AA1:queue")["payload"]["provenance"]
    assert provenance["type"] == "git_import"
    assert provenance["quote"] is None


@pytest.mark.parametrize("person", ["Rowan", "Morgan2"])
def test_import_keeps_configured_hyphen_suffix(tmp_path, monkeypatch, person):
    monkeypatch.setenv("ORIGIN_PERSON", person)
    origin = f'verbatim-{person}-suffix "Count bolts" (2026-09-02)'
    source = SOURCE.replace("INTENT: MECHANICAL", "INTENT: CONFIRMED", 1).replace(
        "ORIGIN: measured input", f"ORIGIN: {origin}", 1
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"
    result = _run(repo, sha, out, check_roundtrip_cli=True)
    assert result.returncode == 0, "legacy configured hyphen suffix was refused: " + result.stderr
    payload = _chartered_event(out, "charter:AA:AA1:queue")["payload"]
    assert payload["fields"]["origin_raw"] == origin
    assert payload["provenance"]["quote"] == "Count bolts"
    assert payload["provenance"]["reference"] == "2026-09-02"


@pytest.mark.parametrize("token", ["Morgan2-suffix", "RowanExtra", "Rowan2", "Rowan_Extra"])
def test_import_hyphen_residual_never_accepts_foreign_person(tmp_path, monkeypatch, token):
    monkeypatch.setenv("ORIGIN_PERSON", "Rowan")
    source = SOURCE.replace("INTENT: MECHANICAL", "INTENT: CONFIRMED", 1).replace(
        "ORIGIN: measured input", f'ORIGIN: verbatim-{token} "Count bolts" (2026-09-02)', 1
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"
    result = _run(repo, sha, out)
    assert result.returncode == 1, "hyphen residual accepted a foreign person"
    assert "origin-person-refused" in result.stderr
    assert not out.exists()


@pytest.mark.parametrize("instrument", [
    '"Count bolts"',
    'AI wrote "Count bolts" (2026-09-02)',
    '"Count bolts" (2026-09-02) AI-invented',
])
def test_import_hyphen_residual_still_requires_valid_instrument(tmp_path, monkeypatch, instrument):
    monkeypatch.setenv("ORIGIN_PERSON", "Rowan")
    source = SOURCE.replace("INTENT: MECHANICAL", "INTENT: CONFIRMED", 1).replace(
        "ORIGIN: measured input", f"ORIGIN: verbatim-Rowan-suffix {instrument}", 1
    )
    repo, sha = _repo(tmp_path, source)
    out = tmp_path / "shadow"
    result = _run(repo, sha, out)
    assert result.returncode == 1, "hyphen residual fabricated an invalid instrument"
    assert "confirmed-origin-invalid" in result.stderr
    assert not out.exists()
