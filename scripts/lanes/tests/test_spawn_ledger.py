"""spawn_ledger.py (CO3 — wave-current § Queue CO row CO3, the CM8 re-entry).

The mechanical >200k context rail for OMP seats. The prose rail ("hand off
before 200k") was breached silently at #318, #324 and #326, so the seat's own
context size and turn count are now READ from its OMP session JSONL at every
launch and WRITTEN to a ledger the close-records rail reads back.

Seams under test:

  read_context(path)   reading seam — turns and peak context tokens out of an
                       OMP session JSONL, the same file `omp_error_ledger.py`
                       scans
  resolve_claude_transcript(...) / read_claude_context(transcript)
                       Claude ownership seam — one validated descriptor stays
                       open from selection through parsing, then closes on
                       every exit without reopening its pathname
  main(argv)           launch seam (CLI) — one ledger line per launch, the
                       STOP-AND-HAND-OFF line when the recorded peak crosses
                       200,000, and the CM9 D1/D3 path guard on the session
                       path
  append_spawn_line(scratch, line)
                       atomic spawns.tsv append seam (CV11) — one complete
                       line lands intact in `<scratch>/spawns.tsv` even under
                       concurrent, uncoordinated callers; the interface, not
                       lock internals, is what a caller (or a test) can
                       observe
  main(argv, --spawn-line=...)
                       the same seam reached through the CLI a seat actually
                       runs, instead of importing Python
  append_ledger(scratch, lines)
                       existing context.tsv append seam, now backed by the
                       same atomic primitive (CV11 hardens it "the same way");
                       its external content contract is unchanged — proven by
                       every pre-existing test below staying green, plus one
                       new concurrent-append test

Fixtures are REDACTED shapes under `tests/fixtures/spawn_ledger/` — synthesised
counters, no transcript content. `session_324_redacted.jsonl` carries session
#324's own peak, 235,667, across a compaction (so the peak is NOT the last
reading); `session_under_redacted.jsonl` peaks at 148,203.
"""

from __future__ import annotations

import datetime
import errno
import fcntl
import json
import multiprocessing
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import spawn_ledger
from usage_engine_setup import _configured_usage_engine, isolated_environment, real_engine


@pytest.fixture(autouse=True)
def _no_ambient_session_id(monkeypatch):
    """The parent-session field reads these; keep the runner's own out of it."""
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "lanes" / "spawn_ledger.py"
FIXTURES = ROOT / "tests" / "fixtures" / "spawn_ledger"
FIXTURE_324 = FIXTURES / "session_324_redacted.jsonl"
FIXTURE_UNDER = FIXTURES / "session_under_redacted.jsonl"
FIXTURE_DIET_WARN = FIXTURES / "session_diet_warn_redacted.jsonl"
FIXTURE_CLAUDE_OVER = FIXTURES / "claude_over_redacted.jsonl"
FIXTURE_CLAUDE_UNDER = FIXTURES / "claude_under_redacted.jsonl"
FIXTURE_CLAUDE_CORRUPT = FIXTURES / "claude_corrupt_redacted.jsonl"
FIXTURE_OMP_CATALOG_EXTENDED = FIXTURES / "omp_models_extended.json"
FIXTURE_OMP_CATALOG_STANDARD = FIXTURES / "omp_models_standard.json"
CLAUDE_SESSION_A = "11111111-1111-4111-8111-111111111111"
CLAUDE_SESSION_B = "22222222-2222-4222-8222-222222222222"
OMP_SESSION_A = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def _configure_sessions(engine, root):
    engine.source = engine.source.replace(
        'return Path.home() / ".omp" / "agent" / "sessions"',
        f"return Path({str(root)!r})",
    )
    engine.pin()

# Authored into the fixtures; the contract's own number for the #324 peak.
PEAK_324 = 235_667
CURRENT_324 = 51_284
TURNS_324 = 8
PEAK_UNDER = 88_512
TURNS_UNDER = 2
PEAK_DIET_WARN = 148_203
TURNS_DIET_WARN = 3
# The compaction-only fixture: no assistant prompt ever crosses, the sole
# crossing measurement is the compaction event's `tokensBefore`.
FIXTURE_COMPACTION_ONLY = FIXTURES / "session_compaction_only_redacted.jsonl"
PEAK_COMPACTION_ONLY = 217_884
HIGHEST_ASSISTANT_PROMPT_COMPACTION_ONLY = 186_402


# ---------------------------------------------------------------------------
# Claude CLI seam — --harness claude
# ---------------------------------------------------------------------------


def _write_claude_session(path: Path, usage_records: list[dict]) -> Path:
    """Minimal redacted Claude transcript records; no conversation content."""
    records = [
        {
            "type": "assistant",
            "sessionId": "session-redacted",
            "message": {
                "type": "message",
                "role": "assistant",
                "content": [],
                "usage": usage,
            },
        }
        for usage in usage_records
    ]
    path.write_text(
        "".join(json.dumps(record) + "\n" for record in records),
        encoding="utf-8",
    )
    return path

def _install_claude_seat(
    root: Path,
    monkeypatch,
    transcript: Path,
    seat_id: str = CLAUDE_SESSION_A,
) -> Path:
    projects = root / "claude-projects"
    project = projects / "-actual-seat"
    project.mkdir(parents=True, exist_ok=True)
    installed = project / f"{seat_id}.jsonl"
    installed.write_bytes(transcript.read_bytes())
    monkeypatch.setattr(spawn_ledger, "CLAUDE_PROJECTS_DIR", projects)
    return installed


def _claude_context_args(scratch: Path, seat_id: str = CLAUDE_SESSION_A) -> list[str]:
    return [
        "--scratch",
        str(scratch),
        "--harness",
        "claude",
        "--seat-id",
        seat_id,
    ]



def test_claude_explicit_seat_id_wins_over_scratch_and_cwd(
    tmp_path, monkeypatch, capsys
):
    """An explicit seat UUID is authoritative even beside two decoy identities."""
    _install_claude_seat(tmp_path, monkeypatch, FIXTURE_CLAUDE_OVER)
    looks_like_another_seat = tmp_path / "looks-like-another-seat"
    looks_like_another_seat.mkdir()
    decoy = tmp_path / "claude-projects" / spawn_ledger._claude_project_slug(
        looks_like_another_seat
    )
    decoy.mkdir(parents=True)
    _write_claude_session(
        decoy / f"{CLAUDE_SESSION_B}.jsonl", [{"input_tokens": 42}]
    )
    scratch = tmp_path / "watch"
    scratch.mkdir()
    (scratch / "watcher.ready").write_text(
        f"123\t{CLAUDE_SESSION_B}\t{scratch}\t1\t2\n", encoding="utf-8"
    )
    monkeypatch.chdir(looks_like_another_seat)

    exit_code = spawn_ledger.main(
        _claude_context_args(scratch) + ["--label", "DC2-seat"]
    )
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_CROSSED
    assert "--seat-id matched" in captured.err
    lines = _ledger_lines(scratch)
    assert "context=220011" in lines[0]
    assert f"session={CLAUDE_SESSION_A}.jsonl" in lines[0]
    assert lines[1].split("\t")[1] == "STOP-AND-HAND-OFF"


def test_claude_explicit_seat_id_is_normalized_to_lowercase(
    tmp_path, monkeypatch, capsys
):
    _install_claude_seat(
        tmp_path,
        monkeypatch,
        FIXTURE_CLAUDE_UNDER,
        seat_id=OMP_SESSION_A,
    )

    exit_code = spawn_ledger.main(
        _claude_context_args(tmp_path, OMP_SESSION_A.upper())
    )

    assert exit_code == spawn_ledger.EXIT_OK
    assert "--seat-id matched" in capsys.readouterr().err
    assert f"session={OMP_SESSION_A}.jsonl" in _ledger_lines(tmp_path)[0]


def test_claude_seat_id_falls_back_to_watcher_ready_outside_seat_cwd(
    tmp_path, monkeypatch, capsys
):
    _install_claude_seat(tmp_path, monkeypatch, FIXTURE_CLAUDE_UNDER)
    scratch = tmp_path / "watch"
    scratch.mkdir()
    (scratch / "watcher.ready").write_text(
        f"123\t{CLAUDE_SESSION_A}\t{scratch}\t1\t2\n", encoding="utf-8"
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)

    assert spawn_ledger.main(
        ["--scratch", str(scratch), "--harness", "claude"]
    ) == spawn_ledger.EXIT_OK
    capsys.readouterr()
    assert f"session={CLAUDE_SESSION_A}.jsonl" in _ledger_lines(scratch)[0]


def test_watcher_ready_for_another_scratch_is_refused_by_name(
    tmp_path, capsys
):
    scratch = tmp_path / "watch"
    scratch.mkdir()
    other_scratch = tmp_path / "other-watch"
    other_scratch.mkdir()
    (scratch / "watcher.ready").write_text(
        f"123\t{CLAUDE_SESSION_A}\t{other_scratch}\t1\t2\n",
        encoding="utf-8",
    )

    exit_code = spawn_ledger.main(
        ["--scratch", str(scratch), "--harness", "claude"]
    )
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_REFUSED
    assert "spawn_ledger_seat_identity_invalid" in captured.err
    assert _ledger_lines(scratch) == []


def test_claude_missing_seat_id_is_refused_even_when_cwd_looks_like_a_seat(
    tmp_path, monkeypatch, capsys
):
    projects = tmp_path / "claude-projects"
    cwd = tmp_path / "other-seat"
    cwd.mkdir()
    project = projects / spawn_ledger._claude_project_slug(cwd)
    project.mkdir(parents=True)
    _write_claude_session(
        project / f"{CLAUDE_SESSION_B}.jsonl", [{"input_tokens": 42}]
    )
    monkeypatch.setattr(spawn_ledger, "CLAUDE_PROJECTS_DIR", projects)
    monkeypatch.chdir(cwd)
    scratch = tmp_path / "watch"
    scratch.mkdir()

    status = spawn_ledger.main(
        ["--scratch", str(scratch), "--harness", "claude"]
    )
    captured = capsys.readouterr()

    assert status == spawn_ledger.EXIT_REFUSED
    assert "spawn_ledger_seat_id_missing" in captured.err
    assert "missing seat id" in captured.err
    assert _ledger_lines(scratch) == []


def test_claude_override_diagnostic_does_not_echo_private_parent(capsys):
    private_path = "/Us" + "ers/user/private-seat.jsonl"

    resolved = spawn_ledger.resolve_claude_transcript(
        session_id=None,
        cwd=Path("/workspace/redacted-project"),
        environ={"CLAUDE_TRANSCRIPT_PATH": private_path},
    )
    err = capsys.readouterr().err

    assert resolved is None
    assert "trying CLAUDE_TRANSCRIPT_PATH override" in err
    assert str(Path(private_path).parent) not in err


def test_claude_seat_id_accepts_matching_transcript_override(
    tmp_path, monkeypatch, capsys
):
    transcript = _write_claude_session(
        tmp_path / f"{CLAUDE_SESSION_A}.jsonl",
        [{"input_tokens": 42}],
    )
    monkeypatch.setenv("CLAUDE_TRANSCRIPT_PATH", str(transcript))

    exit_code = spawn_ledger.main(_claude_context_args(tmp_path))
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_OK
    assert "CLAUDE_TRANSCRIPT_PATH matched" in captured.err
    assert f"session={transcript.name}" in _ledger_lines(tmp_path)[0]


def test_claude_seat_id_refuses_mismatched_transcript_override_by_name(
    tmp_path, monkeypatch, capsys
):
    transcript = _write_claude_session(
        tmp_path / f"{CLAUDE_SESSION_B}.jsonl",
        [{"input_tokens": 42}],
    )
    monkeypatch.setenv("CLAUDE_TRANSCRIPT_PATH", str(transcript))

    exit_code = spawn_ledger.main(_claude_context_args(tmp_path))
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_REFUSED
    assert "spawn_ledger_claude_transcript_seat_id_mismatch" in captured.err
    assert _ledger_lines(tmp_path) == []


def test_claude_session_id_env_resolves_under_cwd_project_slug(tmp_path, capsys):
    projects = tmp_path / "projects"
    project = projects / "-workspace-redacted-project"
    project.mkdir(parents=True)
    transcript = project / f"{CLAUDE_SESSION_A}.jsonl"
    transcript.write_text("{}\n", encoding="utf-8")

    resolved = spawn_ledger.resolve_claude_transcript(
        session_id=CLAUDE_SESSION_B,
        cwd=Path("/workspace/redacted-project"),
        environ={"CLAUDE_SESSION_ID": CLAUDE_SESSION_A},
        projects_dir=projects,
    )
    err = capsys.readouterr().err

    assert resolved is not None
    try:
        assert resolved.path == transcript.resolve()
    finally:
        resolved.close()
    assert "CLAUDE_SESSION_ID" in err
    assert "--session-id" not in err


def test_claude_project_slug_replaces_slashes_only(tmp_path):
    projects = tmp_path / "projects"
    project = projects / "-workspace-redacted_project.v2"
    project.mkdir(parents=True)
    transcript = project / f"{CLAUDE_SESSION_A}.jsonl"
    transcript.write_text("{}\n", encoding="utf-8")

    resolved = spawn_ledger.resolve_claude_transcript(
        session_id=CLAUDE_SESSION_A,
        cwd=Path("/workspace/redacted_project.v2"),
        environ={},
        projects_dir=projects,
    )

    assert resolved is not None
    try:
        assert resolved.path == transcript.resolve()
    finally:
        resolved.close()


def test_claude_non_uuid_session_id_is_malformed_even_if_a_file_matches(
    tmp_path, capsys
):
    projects = tmp_path / "projects"
    project = projects / "-workspace-redacted-project"
    project.mkdir(parents=True)
    (project / "not-a-uuid.jsonl").write_text("{}\n", encoding="utf-8")

    resolved = spawn_ledger.resolve_claude_transcript(
        session_id="not-a-uuid",
        cwd=Path("/workspace/redacted-project"),
        environ={},
        projects_dir=projects,
    )
    err = capsys.readouterr().err

    assert resolved is None
    assert "--session-id is malformed" in err
    assert "newest-mtime" not in err


def test_claude_without_session_id_uses_newest_project_transcript(tmp_path, capsys):
    projects = tmp_path / "projects"
    project = projects / "-workspace-redacted-project"
    project.mkdir(parents=True)
    older = project / f"{CLAUDE_SESSION_A}.jsonl"
    newer = project / f"{CLAUDE_SESSION_B}.jsonl"
    older.write_text("{}\n", encoding="utf-8")
    newer.write_text("{}\n", encoding="utf-8")
    os.utime(older, (1_700_000_000, 1_700_000_000))
    os.utime(newer, (1_700_000_100, 1_700_000_100))

    resolved = spawn_ledger.resolve_claude_transcript(
        session_id=None,
        cwd=Path("/workspace/redacted-project"),
        environ={},
        projects_dir=projects,
    )
    err = capsys.readouterr().err

    assert resolved is not None
    try:
        assert resolved.path == newer.resolve()
    finally:
        resolved.close()
    assert "newest-mtime" in err


def test_claude_tied_newest_transcripts_are_unavailable(tmp_path, capsys):
    projects = tmp_path / "projects"
    project = projects / "-workspace-redacted-project"
    project.mkdir(parents=True)
    first = project / f"{CLAUDE_SESSION_A}.jsonl"
    second = project / f"{CLAUDE_SESSION_B}.jsonl"
    first.write_text("{}\n", encoding="utf-8")
    second.write_text("{}\n", encoding="utf-8")
    os.utime(first, (1_700_000_000, 1_700_000_000))
    os.utime(second, (1_700_000_000, 1_700_000_000))

    resolved = spawn_ledger.resolve_claude_transcript(
        session_id=None,
        cwd=Path("/workspace/redacted-project"),
        environ={},
        projects_dir=projects,
    )
    err = capsys.readouterr().err

    assert resolved is None
    assert "newest-mtime is tied" in err


def test_claude_tied_newest_transcripts_close_both_descriptors(
    tmp_path, monkeypatch
):
    projects = tmp_path / "projects"
    project = projects / "-workspace-redacted-project"
    project.mkdir(parents=True)
    first = project / f"{CLAUDE_SESSION_A}.jsonl"
    second = project / f"{CLAUDE_SESSION_B}.jsonl"
    first.write_text("{}\n", encoding="utf-8")
    second.write_text("{}\n", encoding="utf-8")
    os.utime(first, (1_700_000_000, 1_700_000_000))
    os.utime(second, (1_700_000_000, 1_700_000_000))
    original_open = os.open
    descriptors = []

    def record_open(path, flags, *args, **kwargs):
        descriptor = original_open(path, flags, *args, **kwargs)
        descriptors.append(descriptor)
        return descriptor

    monkeypatch.setattr(spawn_ledger.os, "open", record_open)
    resolved = spawn_ledger.resolve_claude_transcript(
        session_id=None,
        cwd=Path("/workspace/redacted-project"),
        environ={},
        projects_dir=projects,
    )

    assert resolved is None
    assert len(descriptors) == 2
    for descriptor in descriptors:
        _assert_descriptor_closed(descriptor)


def test_claude_newest_mtime_keeps_at_most_best_and_current_descriptors(
    tmp_path, monkeypatch
):
    projects = tmp_path / "projects"
    project = projects / "-workspace-redacted-project"
    project.mkdir(parents=True)
    candidates = []
    for session_id, mtime in (
        (CLAUDE_SESSION_A, 1_700_000_000),
        (CLAUDE_SESSION_B, 1_700_000_200),
        ("33333333-3333-4333-8333-333333333333", 1_700_000_100),
    ):
        candidate = project / f"{session_id}.jsonl"
        candidate.write_text("{}\n", encoding="utf-8")
        os.utime(candidate, (mtime, mtime))
        candidates.append(candidate)
    original_open = os.open
    original_close = os.close
    live_descriptors = set()
    maximum_live = 0

    def record_open(path, flags, *args, **kwargs):
        nonlocal maximum_live
        descriptor = original_open(path, flags, *args, **kwargs)
        live_descriptors.add(descriptor)
        maximum_live = max(maximum_live, len(live_descriptors))
        return descriptor

    def record_close(descriptor):
        original_close(descriptor)
        live_descriptors.discard(descriptor)

    monkeypatch.setattr(
        Path,
        "glob",
        lambda _project, _pattern: iter(candidates),
    )
    monkeypatch.setattr(spawn_ledger.os, "open", record_open)
    monkeypatch.setattr(spawn_ledger.os, "close", record_close)
    resolved = spawn_ledger.resolve_claude_transcript(
        session_id=None,
        cwd=Path("/workspace/redacted-project"),
        environ={},
        projects_dir=projects,
    )

    assert resolved is not None
    assert resolved.path == candidates[1]
    assert maximum_live == 2
    assert live_descriptors == {resolved.descriptor}
    resolved.close()
    assert live_descriptors == set()


def test_claude_non_integer_token_field_is_unavailable_not_a_stop(
    tmp_path, monkeypatch, capsys
):
    transcript = _write_claude_session(
        tmp_path / "invalid-token.jsonl",
        [{"input_tokens": 200_001.5}],
    )
    _install_claude_seat(tmp_path, monkeypatch, transcript)

    exit_code = spawn_ledger.main(_claude_context_args(tmp_path))
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_MISSING
    assert captured.out.strip() == "UNAVAILABLE"
    assert "STOP-AND-HAND-OFF" not in captured.out
    assert _ledger_lines(tmp_path) == []


def test_claude_last_assistant_under_threshold_has_no_stop(
    tmp_path, monkeypatch, capsys
):
    """Only the last assistant record counts; its missing creation field is 0."""
    _install_claude_seat(tmp_path, monkeypatch, FIXTURE_CLAUDE_UNDER)

    exit_code = spawn_ledger.main(_claude_context_args(tmp_path))
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_OK
    assert "context=40000" in captured.out
    assert "peak=40000" in captured.out
    assert "STOP-AND-HAND-OFF" not in captured.out
    assert len(_ledger_lines(tmp_path)) == 1


def test_claude_truncated_transcript_is_unavailable_not_a_stop(
    tmp_path, monkeypatch, capsys
):
    """Even a valid over-limit prefix cannot produce a STOP from corrupt JSONL."""
    _install_claude_seat(tmp_path, monkeypatch, FIXTURE_CLAUDE_CORRUPT)

    exit_code = spawn_ledger.main(_claude_context_args(tmp_path))
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_MISSING
    assert captured.out.strip() == "UNAVAILABLE"
    assert "STOP-AND-HAND-OFF" not in captured.out
    assert _ledger_lines(tmp_path) == []


def test_claude_unterminated_valid_record_is_unavailable_not_a_stop(
    tmp_path, monkeypatch, capsys
):
    """A valid JSON value is still an incomplete JSONL record without LF."""
    transcript = _write_claude_session(
        tmp_path / "unterminated.jsonl",
        [{"input_tokens": 200_001}],
    )
    transcript.write_bytes(transcript.read_bytes().removesuffix(b"\n"))
    _install_claude_seat(tmp_path, monkeypatch, transcript)

    exit_code = spawn_ledger.main(_claude_context_args(tmp_path))
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_MISSING
    assert captured.out.strip() == "UNAVAILABLE"
    assert "STOP-AND-HAND-OFF" not in captured.out
    assert _ledger_lines(tmp_path) == []


def test_claude_structurally_invalid_record_is_unavailable_not_a_stop(
    tmp_path, monkeypatch, capsys
):
    transcript = _write_claude_session(
        tmp_path / "invalid-record.jsonl",
        [{"input_tokens": 200_001}],
    )
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write('{"type":"assistant","message":{}}\n')
    _install_claude_seat(tmp_path, monkeypatch, transcript)

    exit_code = spawn_ledger.main(_claude_context_args(tmp_path))
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_MISSING
    assert captured.out.strip() == "UNAVAILABLE"
    assert "STOP-AND-HAND-OFF" not in captured.out
    assert _ledger_lines(tmp_path) == []


def test_claude_malformed_seat_id_is_refused_without_fallback(
    tmp_path, monkeypatch, capsys
):
    cwd = tmp_path / "seat"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    exit_code = spawn_ledger.main(
        [
            "--scratch",
            str(tmp_path),
            "--harness",
            "claude",
            "--seat-id",
            "../../seat_id_malformed",
        ]
    )
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_REFUSED
    assert captured.out == ""
    assert "spawn_ledger_seat_id_malformed" in captured.err
    assert _ledger_lines(tmp_path) == []




def test_claude_newest_mtime_unsafe_exit_closes_current_best(
    tmp_path, monkeypatch
):
    projects = tmp_path / "projects"
    project = projects / "-workspace-redacted-project"
    project.mkdir(parents=True)
    valid = _write_claude_session(
        project / f"{CLAUDE_SESSION_A}.jsonl",
        [{"input_tokens": 42}],
    )
    unsafe = _write_claude_session(
        project / "not-a-uuid.jsonl",
        [{"input_tokens": 200_001}],
    )
    original_open = os.open
    descriptors = []

    def record_open(path, flags, *args, **kwargs):
        descriptor = original_open(path, flags, *args, **kwargs)
        descriptors.append(descriptor)
        return descriptor

    monkeypatch.setattr(
        Path,
        "glob",
        lambda _project, _pattern: iter([valid, unsafe]),
    )
    monkeypatch.setattr(spawn_ledger.os, "open", record_open)
    resolved = spawn_ledger.resolve_claude_transcript(
        session_id=None,
        cwd=Path("/workspace/redacted-project"),
        environ={},
        projects_dir=projects,
    )

    assert resolved is None
    assert len(descriptors) == 2
    for descriptor in descriptors:
        _assert_descriptor_closed(descriptor)


def test_claude_unmatched_id_and_project_without_files_are_unavailable(
    tmp_path, capsys
):
    projects = tmp_path / "projects"
    project = projects / "-workspace-redacted-project"
    project.mkdir(parents=True)

    unmatched = spawn_ledger.resolve_claude_transcript(
        session_id="33333333-3333-4333-8333-333333333333",
        cwd=Path("/workspace/redacted-project"),
        environ={},
        projects_dir=projects,
    )
    unmatched_err = capsys.readouterr().err
    no_files = spawn_ledger.resolve_claude_transcript(
        session_id=None,
        cwd=Path("/workspace/redacted-project"),
        environ={},
        projects_dir=projects,
    )
    no_files_err = capsys.readouterr().err

    assert unmatched is None
    assert "--session-id has no matching transcript" in unmatched_err
    assert "newest-mtime" not in unmatched_err
    assert no_files is None
    assert "newest-mtime found no transcripts" in no_files_err




def _assert_descriptor_closed(descriptor: int) -> None:
    with pytest.raises(OSError) as error:
        os.fstat(descriptor)
    assert error.value.errno == errno.EBADF


@pytest.mark.parametrize(
    "replacement_kind",
    ["in_root_symlink", "different_in_root_file", "out_of_root_symlink"],
)
def test_claude_replacement_after_selection_reads_validated_descriptor(
    tmp_path, monkeypatch, capsys, replacement_kind
):
    """Every post-selection swap is irrelevant to the retained descriptor.

    Making every pathname open fail during the read also proves the parser
    does not reopen the selected name after descriptor validation.
    """
    monkeypatch.delenv("CLAUDE_TRANSCRIPT_PATH", raising=False)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    cwd = tmp_path / "workspace" / "redacted-project"
    cwd.mkdir(parents=True)
    monkeypatch.chdir(cwd)
    projects = tmp_path / "projects"
    project = projects / spawn_ledger._claude_project_slug(cwd)
    project.mkdir(parents=True)
    monkeypatch.setattr(spawn_ledger, "CLAUDE_PROJECTS_DIR", projects)
    selected = _write_claude_session(
        project / f"{CLAUDE_SESSION_A}.jsonl",
        [{"input_tokens": 42}],
    )
    in_root_replacement = _write_claude_session(
        project / "replacement.jsonl",
        [{"input_tokens": 200_001}],
    )
    outside_replacement = _write_claude_session(
        tmp_path / "outside.jsonl",
        [{"input_tokens": 200_001}],
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    original_read = spawn_ledger.read_claude_context

    def replace_then_read(transcript):
        if replacement_kind == "different_in_root_file":
            swap = in_root_replacement
        else:
            swap = project / "swap-link.jsonl"
            target = (
                in_root_replacement
                if replacement_kind == "in_root_symlink"
                else outside_replacement
            )
            swap.symlink_to(target)
        os.replace(swap, transcript.path)
        with monkeypatch.context() as read_patch:
            def fail_pathname_reopen(*_args, **_kwargs):
                pytest.fail("Claude read reopened a pathname after validation")

            read_patch.setattr(
                spawn_ledger.os,
                "open",
                fail_pathname_reopen,
            )
            read_patch.setattr(Path, "open", fail_pathname_reopen)
            return original_read(transcript)

    monkeypatch.setattr(spawn_ledger, "read_claude_context", replace_then_read)

    exit_code = spawn_ledger.main(_claude_context_args(scratch))
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_OK
    assert "context=42" in captured.out
    assert "STOP-AND-HAND-OFF" not in captured.out
    assert len(_ledger_lines(scratch)) == 1


def test_claude_read_uses_fstat_validated_descriptor_and_closes_it(
    tmp_path, monkeypatch
):
    transcript_path = _write_claude_session(
        tmp_path / "selected.jsonl",
        [{"input_tokens": 42}],
    )
    original_fstat = os.fstat
    original_fdopen = os.fdopen
    validated_descriptors = []
    read_descriptors = []

    def record_fstat(descriptor):
        metadata = original_fstat(descriptor)
        validated_descriptors.append(descriptor)
        return metadata

    def record_fdopen(descriptor, *args, **kwargs):
        read_descriptors.append(descriptor)
        return original_fdopen(descriptor, *args, **kwargs)

    monkeypatch.setattr(spawn_ledger.os, "fstat", record_fstat)
    selected, failure = spawn_ledger._select_claude_transcript(transcript_path)

    assert failure == ""
    assert selected is not None
    validated_descriptor = validated_descriptors[-1]
    monkeypatch.setattr(spawn_ledger.os, "fdopen", record_fdopen)
    reading = spawn_ledger.read_claude_context(selected)

    assert reading == spawn_ledger.ContextReading(1, 42, 42)
    assert read_descriptors == [validated_descriptor]
    assert selected.descriptor is None
    _assert_descriptor_closed(validated_descriptor)


def test_claude_open_receives_nofollow_flag(tmp_path, monkeypatch):
    transcript_path = _write_claude_session(
        tmp_path / "selected.jsonl",
        [{"input_tokens": 42}],
    )
    original_open = os.open
    observed_flags = []

    def record_open(path, flags, *args, **kwargs):
        observed_flags.append(flags)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(spawn_ledger.os, "open", record_open)
    selected, failure = spawn_ledger._select_claude_transcript(transcript_path)

    assert failure == ""
    assert selected is not None
    selected.close()
    assert observed_flags == [
        os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    ]


class _StatOverride:
    """Real stat metadata with only the named fields replaced.

    Incomplete SimpleNamespace fakes break pytest 9.2 teardown: spawn_ledger.os
    is the global os module, so patching fstat there is process-wide until
    monkeypatch undoes it, and tmp_path teardown calls os.fstat(...).st_size.
    """

    def __init__(self, base, **overrides):
        object.__setattr__(self, "_base", base)
        object.__setattr__(self, "_overrides", overrides)

    def __getattr__(self, name):
        try:
            return self._overrides[name]
        except KeyError:
            return getattr(self._base, name)


def test_claude_candidate_to_resolved_identity_guard_is_independent(
    tmp_path, monkeypatch
):
    transcript_path = _write_claude_session(
        tmp_path / "selected.jsonl",
        [{"input_tokens": 42}],
    )
    original_stat = Path.stat
    original_fstat = os.fstat
    stat_calls = 0
    opened_descriptors = []

    def shifted(metadata):
        return _StatOverride(metadata, st_ino=metadata.st_ino + 1)

    def resolved_identity_differs(path, *args, **kwargs):
        nonlocal stat_calls
        metadata = original_stat(path, *args, **kwargs)
        if path == transcript_path:
            stat_calls += 1
            if stat_calls == 2:
                return shifted(metadata)
        return metadata

    def opened_matches_resolved(descriptor):
        opened_descriptors.append(descriptor)
        return shifted(original_fstat(descriptor))

    monkeypatch.setattr(Path, "stat", resolved_identity_differs)
    monkeypatch.setattr(spawn_ledger.os, "fstat", opened_matches_resolved)
    selected, failure = spawn_ledger._select_claude_transcript(transcript_path)

    assert selected is None
    assert failure == "inconsistent identity"
    assert stat_calls == 2
    assert opened_descriptors == []


@pytest.mark.parametrize(
    "guard",
    ["device_mismatch", "inode_mismatch", "non_regular_type"],
)
def test_claude_descriptor_guard_rejects_each_mismatch_independently(
    tmp_path, monkeypatch, guard
):
    """Only the named fstat property differs, so each guard is load-bearing."""
    transcript_path = _write_claude_session(
        tmp_path / "selected.jsonl",
        [{"input_tokens": 42}],
    )
    original_fstat = os.fstat
    opened_descriptors = []

    def mismatched_fstat(descriptor):
        metadata = original_fstat(descriptor)
        opened_descriptors.append(descriptor)
        if guard == "non_regular_type":
            return _StatOverride(metadata, st_mode=stat.S_IFIFO | 0o600)
        if guard == "device_mismatch":
            return _StatOverride(metadata, st_dev=metadata.st_dev + 1)
        return _StatOverride(metadata, st_ino=metadata.st_ino + 1)

    monkeypatch.setattr(spawn_ledger.os, "fstat", mismatched_fstat)
    selected, failure = spawn_ledger._select_claude_transcript(transcript_path)

    assert selected is None
    assert failure == "inconsistent identity"
    assert len(opened_descriptors) == 1
    with pytest.raises(OSError) as error:
        original_fstat(opened_descriptors[0])
    assert error.value.errno == errno.EBADF


def test_claude_containment_guard_rejects_regular_file_alone(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    outside = _write_claude_session(
        tmp_path / "outside.jsonl",
        [{"input_tokens": 42}],
    )

    selected, failure = spawn_ledger._select_claude_transcript(outside, root=root)
    if selected is not None:
        selected.close()

    assert selected is None
    assert failure == "outside root"


def test_claude_parse_error_closes_validated_descriptor(tmp_path):
    transcript_path = tmp_path / "corrupt.jsonl"
    transcript_path.write_text("{broken-json\n", encoding="utf-8")
    selected, failure = spawn_ledger._select_claude_transcript(transcript_path)

    assert failure == ""
    assert selected is not None
    descriptor = selected.descriptor
    assert descriptor is not None
    assert spawn_ledger.read_claude_context(selected) is None
    _assert_descriptor_closed(descriptor)


def test_claude_threshold_exit_closes_validated_descriptor(
    tmp_path, monkeypatch, capsys
):
    transcript_path = _write_claude_session(
        tmp_path / "over.jsonl",
        [{"input_tokens": 200_001}],
    )
    installed = _install_claude_seat(tmp_path, monkeypatch, transcript_path)
    expected = installed.stat()
    original_fstat = os.fstat
    transcript_descriptors = []

    def record_transcript_fstat(descriptor):
        metadata = original_fstat(descriptor)
        if (
            metadata.st_dev == expected.st_dev
            and metadata.st_ino == expected.st_ino
        ):
            transcript_descriptors.append(descriptor)
        return metadata

    monkeypatch.setattr(spawn_ledger.os, "fstat", record_transcript_fstat)
    exit_code = spawn_ledger.main(_claude_context_args(tmp_path))
    capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_CROSSED
    assert len(transcript_descriptors) == 1
    with pytest.raises(OSError) as error:
        original_fstat(transcript_descriptors[0])
    assert error.value.errno == errno.EBADF


def test_claude_unexpected_parse_exception_closes_validated_descriptor(
    tmp_path, monkeypatch
):
    transcript_path = _write_claude_session(
        tmp_path / "selected.jsonl",
        [{"input_tokens": 42}],
    )
    selected, failure = spawn_ledger._select_claude_transcript(transcript_path)

    assert failure == ""
    assert selected is not None
    descriptor = selected.descriptor
    assert descriptor is not None
    monkeypatch.setattr(
        spawn_ledger.json,
        "loads",
        lambda _line: (_ for _ in ()).throw(RuntimeError("injected parse error")),
    )

    with pytest.raises(RuntimeError, match="injected parse error"):
        spawn_ledger.read_claude_context(selected)
    _assert_descriptor_closed(descriptor)


def test_claude_unavailable_without_nofollow_primitive(
    tmp_path, monkeypatch, capsys
):
    transcript = _write_claude_session(
        tmp_path / "selected.jsonl",
        [{"input_tokens": 42}],
    )
    _install_claude_seat(tmp_path, monkeypatch, transcript)
    monkeypatch.delattr(os, "O_NOFOLLOW")

    exit_code = spawn_ledger.main(_claude_context_args(tmp_path))
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_MISSING
    assert captured.out.strip() == "UNAVAILABLE"
    assert _ledger_lines(tmp_path) == []


def test_claude_transcript_without_assistant_records_is_unavailable(
    tmp_path, monkeypatch, capsys
):
    wrong = tmp_path / "wrong.jsonl"
    wrong.write_text('{"type":"user","message":{"role":"user","content":[]}}\n')
    _install_claude_seat(tmp_path, monkeypatch, wrong)

    exit_code = spawn_ledger.main(_claude_context_args(tmp_path))
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_MISSING
    assert captured.out.strip() == "UNAVAILABLE"
    assert "STOP-AND-HAND-OFF" not in captured.out
    assert _ledger_lines(tmp_path) == []


# ---------------------------------------------------------------------------
# Reading seam — read_context(path)
# ---------------------------------------------------------------------------


def test_read_context_reports_the_324_peak_across_a_compaction():
    """The peak is the highest context the seat ever held, not the last one.

    #324 compacted after crossing; a reader that reported only the current
    context would report 51,284 and the rail would never fire.
    """
    reading = spawn_ledger.read_context(FIXTURE_324)
    assert reading.peak_tokens == PEAK_324
    assert reading.context_tokens == CURRENT_324
    assert reading.turns == TURNS_324


def test_read_context_counts_a_compaction_only_crossing(capsys):
    """A crossing whose ONLY measurement is a compaction event.

    When a large tool result pushes the window past the limit and OMP compacts
    before the next assistant prompt is recorded, `contextSnapshot` never sees
    the crossing — `tokensBefore` is the only place it exists. A reader that
    looked at assistant turns alone would report 186,402 and miss it, a false
    negative on exactly the event this rail exists to catch.
    """
    reading = spawn_ledger.read_context(FIXTURE_COMPACTION_ONLY)
    assert reading.peak_tokens == PEAK_COMPACTION_ONLY
    assert reading.peak_tokens > HIGHEST_ASSISTANT_PROMPT_COMPACTION_ONLY


def test_launch_on_a_compaction_only_crossing_emits_the_handoff_line(
    tmp_path, capsys
):
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_COMPACTION_ONLY),
         "--allow-path"]
    )
    capsys.readouterr()
    assert exit_code == 3
    lines = _ledger_lines(tmp_path)
    assert f"peak={PEAK_COMPACTION_ONLY}" in lines[0]
    assert lines[1].split("\t")[1] == "STOP-AND-HAND-OFF"


def test_read_context_reports_an_under_threshold_session():
    reading = spawn_ledger.read_context(FIXTURE_UNDER)
    assert reading.peak_tokens == PEAK_UNDER
    assert reading.context_tokens == PEAK_UNDER
    assert reading.turns == TURNS_UNDER


def test_read_context_reports_a_diet_warn_session():
    reading = spawn_ledger.read_context(FIXTURE_DIET_WARN)
    assert reading.peak_tokens == PEAK_DIET_WARN
    assert reading.context_tokens == PEAK_DIET_WARN
    assert reading.turns == TURNS_DIET_WARN


# ---------------------------------------------------------------------------
# Model-aware STOP limit (rails/spawn-ledger-model)
# ---------------------------------------------------------------------------


def _handoff_limit(lines: list[str]) -> int | None:
    for line in lines:
        fields = line.split("\t")
        if len(fields) > 4 and fields[1] == "STOP-AND-HAND-OFF":
            for field in fields:
                if field.startswith("limit="):
                    return int(field.split("=", 1)[1])
    return None


def test_model_aware_limit_1m_suffix_is_300000():
    reading = spawn_ledger.ContextReading(
        turns=1, context_tokens=350_000, peak_tokens=350_000
    )
    lines = spawn_ledger.format_ledger_lines(
        reading, limit=spawn_ledger.resolve_context_limit("claude-opus-5[1m]")
    )
    assert _handoff_limit(lines) == 300_000


@pytest.mark.parametrize(
    ("model", "default_stop"),
    [
        ("claude-opus-5-5", 300_000),
        ("claude-opus-5[1m]", 300_000),
        ("claude-opus-5", 200_000),
    ],
)
@pytest.mark.parametrize("kind", spawn_ledger.SUPPORTED_KINDS)
def test_model_kind_rail_matrix_agrees_on_native_model_limit(
    model, default_stop, kind, monkeypatch
):
    monkeypatch.delenv("LAUNCH_SEAT_STOP_TOKENS", raising=False)
    rails = spawn_ledger.resolve_context_rails(model, kind=kind)
    if kind in spawn_ledger.SELF_CONTAINED_KINDS:
        assert rails == (None, None), (
            f"ledger row: {kind} must record context without directives"
        )
    else:
        if kind in ("ROLL", "continuation") and default_stop == 300_000:
            expected = (300_000, 360_000)
        else:
            expected = (
                default_stop - (60_000 if default_stop == 300_000 else 50_000),
                default_stop,
            )
        assert rails == expected, (
            f"ledger row: {model} {kind} must match launcher watcher rails"
        )


def test_roll_1m_defaults_to_300000_wrap_and_360000_stop(monkeypatch):
    monkeypatch.delenv("LAUNCH_SEAT_STOP_TOKENS", raising=False)
    assert spawn_ledger.resolve_context_rails(
        "claude-opus-5-5", kind="ROLL"
    ) == (300_000, 360_000)


def test_continuation_1m_defaults_to_300000_wrap_and_360000_stop(monkeypatch):
    monkeypatch.delenv("LAUNCH_SEAT_STOP_TOKENS", raising=False)
    assert spawn_ledger.resolve_context_rails(
        "claude-opus-5-5", kind="continuation"
    ) == (300_000, 360_000)


def test_roll_1m_explicit_stop_override_suppresses_fresh_defaults(monkeypatch):
    monkeypatch.setenv("LAUNCH_SEAT_STOP_TOKENS", "300000")
    assert spawn_ledger.resolve_context_rails(
        "claude-opus-5-5", kind="ROLL"
    ) == (240_000, 300_000)


def test_roll_sub_1m_window_does_not_get_fresh_defaults(monkeypatch):
    monkeypatch.delenv("LAUNCH_SEAT_STOP_TOKENS", raising=False)
    monkeypatch.setattr(spawn_ledger, "resolve_context_window", lambda *_: 500_000)
    monkeypatch.setattr(spawn_ledger, "_context_limit_from_window", lambda *_: 300_000)
    assert spawn_ledger.resolve_context_rails(
        "fixture/half-million", kind="ROLL", harness="omp"
    ) == (240_000, 300_000)


def test_wrap_override_must_fit_the_model_window():
    with pytest.raises(
        ValueError,
        match="wrap_tokens plus 60000 exceeds the model context window",
    ):
        spawn_ledger.resolve_context_rails(
            "claude-opus-5", kind="ROLL", wrap_tokens=150_000
        )


def test_wrap_override_refuses_arbitrary_size_without_integer_overflow():
    with pytest.raises(
        ValueError,
        match="wrap_tokens plus 60000 exceeds the model context window",
    ):
        spawn_ledger.resolve_context_rails(
            "claude-opus-5-5",
            kind="ROLL",
            wrap_tokens=9_223_372_036_854_775_807,
        )


def test_model_aware_limit_standard_id_is_200000():
    reading = spawn_ledger.ContextReading(
        turns=1, context_tokens=250_000, peak_tokens=250_000
    )
    lines = spawn_ledger.format_ledger_lines(
        reading, limit=spawn_ledger.resolve_context_limit("claude-opus-5")
    )
    assert _handoff_limit(lines) == 200_000


def test_claude_sonnet_windows_are_native_1m():
    rows = [
        tuple(raw.split("\t"))
        for raw in spawn_ledger.MODEL_WINDOW_TABLE.read_text(
            encoding="utf-8"
        ).splitlines()
        if raw and not raw.startswith("#")
    ]
    for model in ("claude-sonnet-5-5", "claude-sonnet-5"):
        assert ("model", model, "1000000") in rows, (
            f"{model} must be an exact model row at 1000000"
        )
        assert spawn_ledger.lookup_claude_table_window(model) == 1_000_000
        assert spawn_ledger.resolve_context_window(model) == 1_000_000


def test_model_aware_limit_no_model_is_200000():
    reading = spawn_ledger.ContextReading(
        turns=1, context_tokens=250_000, peak_tokens=250_000
    )
    lines = spawn_ledger.format_ledger_lines(
        reading, limit=spawn_ledger.resolve_context_limit(None)
    )
    assert _handoff_limit(lines) == 200_000


def test_model_aware_limit_env_non_empty_overrides(monkeypatch):
    monkeypatch.setenv("LAUNCH_SEAT_STOP_TOKENS", "150000")
    reading = spawn_ledger.ContextReading(
        turns=1, context_tokens=200_000, peak_tokens=200_000
    )
    lines = spawn_ledger.format_ledger_lines(
        reading, limit=spawn_ledger.resolve_context_limit("claude-opus-5[1m]")
    )
    assert _handoff_limit(lines) == 150_000


def test_model_aware_limit_env_empty_is_default(monkeypatch):
    monkeypatch.setenv("LAUNCH_SEAT_STOP_TOKENS", "")
    reading = spawn_ledger.ContextReading(
        turns=1, context_tokens=350_000, peak_tokens=350_000
    )
    lines = spawn_ledger.format_ledger_lines(
        reading, limit=spawn_ledger.resolve_context_limit("claude-opus-5[1m]")
    )
    assert _handoff_limit(lines) == 300_000


def test_model_aware_limit_env_non_integer_refused_by_name(monkeypatch, capsys):
    monkeypatch.setenv("LAUNCH_SEAT_STOP_TOKENS", "not-a-number")
    with pytest.raises(SystemExit) as exc_info:
        spawn_ledger.resolve_context_limit("claude-opus-5[1m]")
    assert exc_info.value.code == spawn_ledger.EXIT_REFUSED
    captured = capsys.readouterr()
    assert "LAUNCH_SEAT_STOP_TOKENS" in captured.err
    assert "not-a-number" in captured.err


def test_model_aware_limit_env_override_invalid_model_refused_by_launcher_name(
    monkeypatch, capsys,
):
    monkeypatch.setenv("LAUNCH_SEAT_STOP_TOKENS", "250000")
    with pytest.raises(SystemExit) as exc_info:
        spawn_ledger.resolve_context_limit("not-valid")
    assert exc_info.value.code == spawn_ledger.EXIT_REFUSED
    captured = capsys.readouterr()
    assert "launch_seat_model_unpinned" in captured.err
    assert "not-valid" in captured.err
    assert captured.out == ""
    assert "250000" not in captured.err


def test_omp_extended_catalog_caps_limit_at_300000(monkeypatch):
    monkeypatch.setenv(
        "LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_EXTENDED)
    )
    assert (
        spawn_ledger.resolve_context_limit(
            "openai-codex/gpt-5.6-sol", harness="omp"
        )
        == 300_000
    )


def test_omp_standard_catalog_uses_272000_limit(monkeypatch):
    monkeypatch.setenv(
        "LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_STANDARD)
    )
    assert (
        spawn_ledger.resolve_context_limit(
            "openai-codex/gpt-5.6-sol", harness="omp"
        )
        == 272_000
    )


def test_omp_unset_catalog_uses_subprocess_catalog(monkeypatch):
    monkeypatch.delenv("LAUNCH_SEAT_OMP_CATALOG", raising=False)
    catalog = json.dumps(
        {
            "models": [
                {
                    "selector": "openai-codex/gpt-5.6-sol",
                    "contextWindow": 272_000,
                }
            ]
        }
    )
    native_run = subprocess.run
    run = Mock(return_value=SimpleNamespace(stdout=catalog))
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs:
        run(argv, **kwargs) if argv[0] == "omp" else native_run(argv, **kwargs))

    assert (
        spawn_ledger.resolve_context_limit(
            "openai-codex/gpt-5.6-sol", harness="omp"
        )
        == 272_000
    )
    run.assert_called_once_with(
        ["omp", "models", "--json"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize(
    "error",
    [
        subprocess.CalledProcessError(1, ["omp", "models", "--json"]),
        OSError("catalog unavailable"),
    ],
    ids=["called-process-error", "os-error"],
)
def test_omp_unset_catalog_subprocess_failure_is_named_refusal(
    error, monkeypatch, capsys
):
    monkeypatch.delenv("LAUNCH_SEAT_OMP_CATALOG", raising=False)

    native_run = subprocess.run
    run = Mock(side_effect=error)
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs:
        run(argv, **kwargs) if argv[0] == "omp" else native_run(argv, **kwargs))

    with pytest.raises(SystemExit) as exc_info:
        spawn_ledger.resolve_context_limit(
            "openai-codex/gpt-5.6-sol", harness="omp"
        )

    captured = capsys.readouterr()
    assert exc_info.value.code == spawn_ledger.EXIT_REFUSED
    assert captured.out == ""
    assert "launch_seat_model_window_unknown" in captured.err
    assert "lane_engine_catalog_unavailable" in captured.err
    run.assert_called_once_with(
        ["omp", "models", "--json"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize(
    "model",
    [
        "xai-oauth/grok-4.7",
        "fixture/missing-window",
        "fixture/zero-window",
        "fixture/string-window",
        "fixture/absent-window",
    ],
)
def test_omp_unknown_or_invalid_window_is_refused_by_name(
    model, monkeypatch, capsys
):
    monkeypatch.setenv(
        "LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_EXTENDED)
    )
    with pytest.raises(SystemExit) as exc_info:
        spawn_ledger.resolve_context_limit(model, harness="omp")
    assert exc_info.value.code == spawn_ledger.EXIT_REFUSED
    captured = capsys.readouterr()
    assert "launch_seat_model_window_unknown" in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("model", ["claude-opus-5", "provider/model"])
def test_omp_rejects_non_selector_model_ids(model, monkeypatch, capsys):
    monkeypatch.setenv(
        "LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_EXTENDED)
    )
    with pytest.raises(SystemExit) as exc_info:
        spawn_ledger.resolve_context_limit(model, harness="omp")
    assert exc_info.value.code == spawn_ledger.EXIT_REFUSED
    captured = capsys.readouterr()
    assert "launch_seat_model_unpinned" in captured.err
    assert captured.out == ""


def test_context_limit_rejects_invalid_harness_by_name(monkeypatch, capsys):
    monkeypatch.setenv(
        "LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_EXTENDED)
    )
    with pytest.raises(SystemExit) as exc_info:
        spawn_ledger.resolve_context_limit(
            "openai-codex/gpt-5.6-sol", harness="invalid"
        )
    assert exc_info.value.code == spawn_ledger.EXIT_REFUSED
    captured = capsys.readouterr()
    assert "launch_seat_harness_invalid" in captured.err
    assert captured.out == ""


def test_model_aware_limit_env_override_wins_after_validating_1m_model(monkeypatch):
    monkeypatch.setenv("LAUNCH_SEAT_STOP_TOKENS", "250000")
    reading = spawn_ledger.ContextReading(
        turns=1, context_tokens=260_000, peak_tokens=260_000
    )
    lines = spawn_ledger.format_ledger_lines(
        reading, limit=spawn_ledger.resolve_context_limit("claude-opus-5[1m]")
    )
    assert _handoff_limit(lines) == 250_000


def test_cli_env_override_invalid_model_refused_by_launcher_name(
    tmp_path, monkeypatch, capsys,
):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("LAUNCH_SEAT_STOP_TOKENS", "250000")
    with pytest.raises(SystemExit) as exc_info:
        spawn_ledger.main(
            [
                "--scratch",
                str(scratch),
                "--session",
                str(FIXTURE_324),
                "--allow-path",
                "--label",
                "cli-invalid",
                "--model",
                "not-valid",
            ]
        )
    assert exc_info.value.code == spawn_ledger.EXIT_REFUSED
    captured = capsys.readouterr()
    assert "launch_seat_model_unpinned" in captured.err
    assert "not-valid" in captured.err
    assert not (scratch / "context.tsv").exists()


def test_cli_model_1m_suffix_threads_300000_limit(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    exit_code = spawn_ledger.main(
        [
            "--scratch",
            str(scratch),
            "--session",
            str(FIXTURE_324),
            "--allow-path",
            "--label",
            "cli-1m",
            "--model",
            "claude-opus-5[1m]",
        ]
    )
    assert exit_code == spawn_ledger.EXIT_OK
    assert _handoff_limit(_ledger_lines(scratch)) is None


def _director_rearm_argv(scratch):
    # The argv shape the launcher's re-arm line hands the measurement helper:
    # harness, scratch, label, seat id, model and `--kind DIRECTOR`.
    return [
        "--harness",
        "claude",
        "--scratch",
        str(scratch),
        "--label",
        "director-rearm",
        "--seat-id",
        CLAUDE_SESSION_A,
        "--model",
        "claude-opus-5-5",
        "--kind",
        "DIRECTOR",
    ]


def test_director_rearm_kind_is_accepted_and_self_contained(
    tmp_path, monkeypatch, capsys
):
    _install_claude_seat(tmp_path, monkeypatch, FIXTURE_CLAUDE_OVER)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    exit_code = spawn_ledger.main(_director_rearm_argv(scratch))
    assert exit_code == spawn_ledger.EXIT_OK
    assert "DIRECTOR" in spawn_ledger.SUPPORTED_KINDS
    assert spawn_ledger.resolve_context_rails(
        "claude-opus-5-5", kind="DIRECTOR"
    ) == (None, None)


def test_no_directives_roll_past_stop_writes_only_the_launch_line(
    tmp_path, capsys
):
    """A design seat's watch measures as ROLL but is never told to hand off."""
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_324),
         "--allow-path", "--label", "design-seat", "--model", "claude-opus-5",
         "--kind", "ROLL", "--no-directives"]
    )
    out = capsys.readouterr().out
    lines = _ledger_lines(tmp_path)
    assert _directive_kinds(lines) == ["launch"], lines
    assert "peak=235667" in lines[0]
    assert "STOP-AND-HAND-OFF" not in out
    assert "DIET-WARN" not in out
    assert "hand off to a continuation seat" not in out
    assert exit_code == spawn_ledger.EXIT_OK


def test_unknown_rearm_kind_is_still_refused(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    argv = _director_rearm_argv(scratch)
    argv[-1] = "NOT-A-KIND"
    with pytest.raises(SystemExit) as exc_info:
        spawn_ledger.main(argv)
    assert exc_info.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    assert not (scratch / "context.tsv").exists()


def test_cli_standard_model_threads_200000_limit(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    exit_code = spawn_ledger.main(
        [
            "--scratch",
            str(scratch),
            "--session",
            str(FIXTURE_324),
            "--allow-path",
            "--label",
            "cli-standard",
            "--model",
            "claude-opus-5",
        ]
    )
    assert exit_code == spawn_ledger.EXIT_CROSSED
    assert _handoff_limit(_ledger_lines(scratch)) == 200_000


# ---------------------------------------------------------------------------
# Launch seam — main(argv) writes `<scratch>/context.tsv`
# ---------------------------------------------------------------------------


def _ledger_lines(scratch: Path) -> list[str]:
    path = scratch / "context.tsv"
    if not path.is_file():
        return []
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _write_session(
    path: Path,
    prompt_tokens: list[int],
    *,
    with_title_record: bool = False,
    session_id: str = "redacted",
) -> Path:
    """A minimal OMP session JSONL carrying only the counters under test.

    `with_title_record=True` prepends OMP 18.1.14's `title` record ahead of
    the `session` record (CV9) — the shape that broke line-1-only binding.
    """
    lines = []
    if with_title_record:
        lines.append(
            json.dumps(
                {
                    "type": "title",
                    "v": 1,
                    "title": "REDACTED",
                    "source": "auto",
                    "updatedAt": "2026-09-08T04:00:00.000Z",
                    "pad": "",
                }
            )
        )
    lines.append(
        json.dumps(
            {
                "type": "session",
                "version": 3,
                "id": session_id,
                "timestamp": "2026-09-08T04:00:00.000Z",
                "cwd": "/tmp/redacted",
                "title": "REDACTED",
            }
        )
    )
    for i, tokens in enumerate(prompt_tokens, start=1):
        lines.append(
            json.dumps(
                {
                    "type": "message",
                    "id": f"a{i}",
                    "timestamp": f"2026-09-08T04:0{i}:00.000Z",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "REDACTED"}],
                        "contextSnapshot": {
                            "promptTokens": tokens,
                            "nonMessageTokens": 18916,
                            "compactionEpoch": 0,
                        },
                    },
                }
            )
        )
    path.write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
    return path


def _write_omp_uuid_session(
    root: Path,
    session_id: str,
    prompts: list[int],
    *,
    directory: str = "-seat",
    recorded_id: str | None = None,
    timestamp_prefix: str = "2026-09-22T15-11-11-226Z",
) -> Path:
    session_dir = root / directory
    session_dir.mkdir(parents=True, exist_ok=True)
    return _write_session(
        session_dir / f"{timestamp_prefix}_{session_id}.jsonl",
        prompts,
        session_id=session_id if recorded_id is None else recorded_id,
    )


def test_omp_seat_id_resolves_timestamp_prefixed_transcript_and_records_measurement(
    tmp_path, monkeypatch, capsys, real_engine
):
    sessions = tmp_path / "sessions"
    transcript = _write_omp_uuid_session(sessions, OMP_SESSION_A, [12_000, 34_000])
    _configure_sessions(real_engine, sessions)
    monkeypatch.setenv(
        "LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_STANDARD)
    )

    exit_code = spawn_ledger.main(
        [
            "--harness",
            "omp",
            "--scratch",
            str(tmp_path),
            "--seat-id",
            OMP_SESSION_A,
            "--model",
            "openai-codex/gpt-5.6-sol",
            "--label",
            "DG2",
        ]
    )

    assert exit_code == spawn_ledger.EXIT_OK
    assert capsys.readouterr().err == ""
    line = _ledger_lines(tmp_path)[0]
    assert "context=34000" in line
    assert "peak=34000" in line
    assert "bound=match" in line
    assert f"session={transcript.name}" in line


def test_omp_explicit_seat_id_is_validated_with_compatibility_session(
    tmp_path, capsys
):
    exit_code = spawn_ledger.main(
        [
            "--scratch",
            str(tmp_path),
            "--seat-id",
            "not-a-uuid",
            "--session",
            str(FIXTURE_UNDER),
            "--allow-path",
        ]
    )
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_REFUSED
    assert "spawn_ledger_seat_id_malformed" in captured.err
    assert _ledger_lines(tmp_path) == []


def test_omp_seat_id_and_compatibility_session_must_name_same_seat(
    tmp_path, monkeypatch, capsys, real_engine
):
    sessions = tmp_path / "sessions"
    _write_omp_uuid_session(sessions, OMP_SESSION_A, [34_000])
    other = _write_omp_uuid_session(sessions, CLAUDE_SESSION_B, [21_000])
    _configure_sessions(real_engine, sessions)

    exit_code = spawn_ledger.main(
        [
            "--scratch",
            str(tmp_path),
            "--seat-id",
            OMP_SESSION_A,
            "--session",
            str(other),
        ]
    )
    captured = capsys.readouterr()

    assert exit_code == spawn_ledger.EXIT_REFUSED
    assert "spawn_ledger_seat_id_session_conflict" in captured.err
    assert _ledger_lines(tmp_path) == []


def test_omp_session_id_rejects_path_alias_as_malformed(tmp_path, capsys):
    assert spawn_ledger.resolve_omp_transcript(
        str(tmp_path / "seat.jsonl"), tmp_path
    ) is None
    err = capsys.readouterr().err
    assert err == (
        "spawn_ledger.py: secondary --session-id is malformed: "
        f"{str(tmp_path / 'seat.jsonl')!r} (spawn_ledger_omp_session_id_malformed)\n"
    ), err


def test_omp_session_id_refuses_no_match_by_name(tmp_path, capsys):
    assert spawn_ledger.resolve_omp_transcript(OMP_SESSION_A, tmp_path) is None
    err = capsys.readouterr().err
    assert err == (
        "spawn_ledger.py: secondary --session-id has no matching transcript: "
        f"{OMP_SESSION_A} (spawn_ledger_omp_session_id_no_match)\n"
    ), err


def test_omp_session_id_refuses_differently_prefixed_duplicate_matches_by_name(
    tmp_path, capsys, real_engine
):
    _write_omp_uuid_session(tmp_path, OMP_SESSION_A, [1])
    _write_omp_uuid_session(
        tmp_path,
        OMP_SESSION_A,
        [2],
        timestamp_prefix="2026-09-22T15-12-12-227Z",
    )
    _configure_sessions(real_engine, tmp_path)

    assert spawn_ledger.resolve_omp_transcript(OMP_SESSION_A, tmp_path) is None
    err = capsys.readouterr().err
    assert err == (
        "spawn_ledger.py: secondary --session-id matched 2 transcripts: "
        f"{OMP_SESSION_A} (spawn_ledger_omp_session_id_multiple_matches)\n"
    ), err


def test_omp_session_id_refuses_leading_id_mismatch_without_fallback(
    tmp_path, capsys, real_engine
):
    _write_omp_uuid_session(
        tmp_path,
        OMP_SESSION_A,
        [1],
        recorded_id="ffffffff-eeee-4ddd-8ccc-bbbbbbbbbbbb",
    )
    older = tmp_path / "-older"
    older.mkdir()
    _write_session(older / "older.jsonl", [2], session_id=OMP_SESSION_A)
    _configure_sessions(real_engine, tmp_path)

    assert spawn_ledger.resolve_omp_transcript(OMP_SESSION_A, tmp_path) is None
    err = capsys.readouterr().err
    assert err == (
        "spawn_ledger.py: secondary transcript leading session.id does not match: "
        f"{OMP_SESSION_A} (spawn_ledger_omp_session_id_mismatch)\n"
    ), err


def test_omp_session_id_refuses_symlink_match_outside_sessions(tmp_path, capsys, real_engine):
    sessions = tmp_path / "sessions"
    session_dir = sessions / "-seat"
    session_dir.mkdir(parents=True)
    outside = _write_session(
        tmp_path / "outside.jsonl", [1], session_id=OMP_SESSION_A
    )
    (session_dir / f"2026-09-22T15-11-11-226Z_{OMP_SESSION_A}.jsonl").symlink_to(
        outside
    )
    _configure_sessions(real_engine, sessions)

    assert spawn_ledger.resolve_omp_transcript(OMP_SESSION_A, sessions) is None
    err = capsys.readouterr().err
    assert err == (
        "spawn_ledger.py: secondary --session-id matched an unsafe transcript: "
        f"{OMP_SESSION_A} (spawn_ledger_omp_session_unsafe)\n"
    ), err


def test_launch_under_the_limit_writes_one_line_and_exits_zero(tmp_path, capsys):
    """One launch, one ledger line, carrying the counters the seat cannot see."""
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_UNDER),
         "--allow-path", "--label", "CO3-builder"]
    )
    out = capsys.readouterr().out
    assert exit_code == 0
    lines = _ledger_lines(tmp_path)
    assert len(lines) == 1
    assert "turns=2" in lines[0]
    assert "peak=88512" in lines[0]
    assert "context=88512" in lines[0]
    assert "CO3-builder" in lines[0]
    assert "session_under_redacted.jsonl" in lines[0]
    assert "STOP-AND-HAND-OFF" not in "\n".join(lines)
    assert "STOP-AND-HAND-OFF" not in out
    assert "DIET-WARN" not in "\n".join(lines)
    assert "DIET-WARN" not in out


def test_launch_over_the_limit_writes_the_handoff_line_and_exits_three(
    tmp_path, capsys
):
    """The #324 crossing: peak 235,667 → a STOP-AND-HAND-OFF line, exit 3.

    Exit 3 is the point of the row — a seat that chains the helper before its
    next launch stops instead of spawning another row on a context it owes a
    hand-off on.
    """
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_324),
         "--allow-path", "--label", "CM8-seat"]
    )
    out = capsys.readouterr().out
    assert exit_code == 3
    lines = _ledger_lines(tmp_path)
    # A first reading this large is also a young session's growth warning.
    assert [line.split("\t")[1] for line in lines] == [
        "launch", "STOP-AND-HAND-OFF", "GROWTH-WARN",
    ]
    assert "peak=235667" in lines[0]
    assert "turns=8" in lines[0]
    assert lines[0].split("\t")[1] == "launch"
    handoff = lines[1]
    assert handoff.split("\t")[1] == "STOP-AND-HAND-OFF"
    assert "peak=235667" in handoff
    assert "limit=200000" in handoff
    # The crossing is visible in the seat's own transcript, not only on disk.
    assert "STOP-AND-HAND-OFF" in out


HANDOFF_MESSAGE = "hand off to a continuation seat before the next launch"


@pytest.mark.parametrize("kind", [None, "ROLL", "continuation"])
def test_handoff_line_names_the_roll_wrap_card(tmp_path, capsys, kind):
    """The hand-off directive names the just-in-time card the seat reads at
    WRAP, both on disk and in the seat's own transcript, so a seat that skimmed
    its core card still meets the pointer when the directive fires. An
    unkinded call is a continuation (the --kind default)."""
    pointer = (
        "; read skills/orchestrate/references/seat-cards/roll-wrap.md § Stop rules"
    )
    kind_args = [] if kind is None else ["--kind", kind]
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_324),
         "--allow-path", "--label", "CDA1b-seat", *kind_args]
    )
    out = capsys.readouterr().out
    assert exit_code == 3
    handoff = _ledger_lines(tmp_path)[1]
    fields = handoff.split("\t")
    assert fields[1] == "STOP-AND-HAND-OFF"
    assert len(fields) == 6
    assert fields[-1].endswith(pointer), handoff
    printed = [line for line in out.splitlines() if "\tSTOP-AND-HAND-OFF\t" in line]
    assert len(printed) == 1
    assert printed[0].endswith(pointer), printed[0]
    assert fields[-1] == HANDOFF_MESSAGE + pointer, handoff


@pytest.mark.parametrize("kind", ["MERGE", "SWEEP"])
def test_merge_and_sweep_handoff_line_has_no_roll_wrap_pointer(tmp_path, capsys, kind):
    """MERGE and SWEEP seats run from merge-sweep.md, so their hand-off
    directive keeps the plain message with no ROLL card pointer."""
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_324),
         "--allow-path", "--label", "CDA1b-seat", "--kind", kind]
    )
    out = capsys.readouterr().out
    assert exit_code == 3
    handoff = _ledger_lines(tmp_path)[1]
    fields = handoff.split("\t")
    assert fields[1] == "STOP-AND-HAND-OFF"
    assert fields[-1] == HANDOFF_MESSAGE, handoff
    printed = [line for line in out.splitlines() if "\tSTOP-AND-HAND-OFF\t" in line]
    assert len(printed) == 1
    assert printed[0].endswith("\t" + HANDOFF_MESSAGE), printed[0]


@pytest.mark.parametrize(
    ("kind", "has_pointer"),
    [("MERGE", False), ("SWEEP", False), ("ROLL", True)],
)
def test_claude_harness_handoff_line_follows_the_kind(
    tmp_path, monkeypatch, capsys, kind, has_pointer
):
    """The watcher measures a Claude seat with `--harness claude --seat-id ...
    --kind <kind>`, so the kind must reach the hand-off line through the
    Claude path too: MERGE and SWEEP keep the plain message, ROLL names the
    roll-wrap card. A MERGE or SWEEP kind dropped on the way falls back to the
    continuation default, which carries the pointer."""
    pointer = (
        "; read skills/orchestrate/references/seat-cards/roll-wrap.md § Stop rules"
    )
    expected = HANDOFF_MESSAGE + (pointer if has_pointer else "")
    _install_claude_seat(tmp_path, monkeypatch, FIXTURE_CLAUDE_OVER)
    scratch = tmp_path / "watch"
    scratch.mkdir()
    exit_code = spawn_ledger.main(
        _claude_context_args(scratch) + ["--label", "CDA1b-seat", "--kind", kind]
    )
    captured = capsys.readouterr()
    assert exit_code == spawn_ledger.EXIT_CROSSED, captured.err
    assert "--seat-id matched" in captured.err
    lines = _ledger_lines(scratch)
    assert f"session={CLAUDE_SESSION_A}.jsonl" in lines[0]
    handoff = lines[1]
    fields = handoff.split("\t")
    assert fields[1] == "STOP-AND-HAND-OFF"
    assert fields[-1] == expected, handoff
    printed = [
        line for line in captured.out.splitlines() if "\tSTOP-AND-HAND-OFF\t" in line
    ]
    assert len(printed) == 1
    assert printed[0].endswith("\t" + expected), printed[0]


def test_launch_in_diet_warn_band_writes_warning_line_and_exits_zero(
    tmp_path, capsys
):
    """Peak 148,203 is in the 120k–200k band → DIET-WARN line, exit 0."""
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_DIET_WARN),
         "--allow-path", "--label", "CV7-diet-warn"]
    )
    out = capsys.readouterr().out
    assert exit_code == 0
    lines = _ledger_lines(tmp_path)
    assert len(lines) == 2
    assert lines[0].split("\t")[1] == "launch"
    warn = lines[1]
    assert warn.split("\t")[1] == "DIET-WARN"
    assert "peak=148203" in warn
    assert "limit=120000" in warn
    assert "DIET-WARN" in out
    assert "STOP-AND-HAND-OFF" not in out


def _directive_kinds(lines: list[str]) -> list[str]:
    kinds = []
    for line in lines:
        fields = line.split("\t")
        if len(fields) > 1:
            kinds.append(fields[1])
    return kinds


def _printed_kind_count(output: str, kind: str) -> int:
    return sum(
        1 for line in output.splitlines()
        if line.split("\t")[1:2] == [kind]
    )


def test_ten_polls_at_the_same_diet_state_write_one_warning(tmp_path, capsys):
    """Ten polls at the same over-limit state produce one DIET-WARN line."""
    printed = 0
    for _ in range(10):
        exit_code = spawn_ledger.main(
            ["--scratch", str(tmp_path), "--session", str(FIXTURE_DIET_WARN),
             "--allow-path", "--label", "diet-once"]
        )
        assert exit_code == 0
        printed += _printed_kind_count(capsys.readouterr().out, "DIET-WARN")
    kinds = _directive_kinds(_ledger_lines(tmp_path))
    assert kinds.count("launch") == 10
    assert kinds.count("DIET-WARN") == 1
    assert printed == 1


def test_diet_to_handoff_emits_a_new_directive_line(tmp_path, capsys):
    """A state change from DIET-WARN to STOP-AND-HAND-OFF emits a new line."""
    assert spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_DIET_WARN),
         "--allow-path", "--label", "same-seat"]
    ) == 0
    capsys.readouterr()
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_324),
         "--allow-path", "--label", "same-seat"]
    )
    out = capsys.readouterr().out
    assert exit_code == 3
    kinds = _directive_kinds(_ledger_lines(tmp_path))
    assert kinds.count("launch") == 2
    assert kinds.count("DIET-WARN") == 1
    assert kinds.count("STOP-AND-HAND-OFF") == 1
    assert _printed_kind_count(out, "STOP-AND-HAND-OFF") == 1
    assert _printed_kind_count(out, "DIET-WARN") == 0


def test_new_label_emits_its_own_diet_warn_line(tmp_path, capsys):
    """A new seat/label starts a new DIET-WARN line."""
    assert spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_DIET_WARN),
         "--allow-path", "--label", "seat-a"]
    ) == 0
    assert spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_DIET_WARN),
         "--allow-path", "--label", "seat-b"]
    ) == 0
    capsys.readouterr()
    lines = _ledger_lines(tmp_path)
    warn = [ln for ln in lines if ln.split("\t")[1:2] == ["DIET-WARN"]]
    assert len(warn) == 2
    assert warn[0].split("\t")[2] == "seat-a"
    assert warn[1].split("\t")[2] == "seat-b"


def test_ten_handoff_polls_write_one_handoff_line(tmp_path, capsys):
    """HANDOFF shares the formatter: ten polls at STOP produce one line."""
    printed = 0
    for _ in range(10):
        exit_code = spawn_ledger.main(
            ["--scratch", str(tmp_path), "--session", str(FIXTURE_324),
             "--allow-path", "--label", "handoff-once"]
        )
        assert exit_code == 3
        printed += _printed_kind_count(
            capsys.readouterr().out, "STOP-AND-HAND-OFF"
        )
    kinds = _directive_kinds(_ledger_lines(tmp_path))
    assert kinds.count("launch") == 10
    assert kinds.count("STOP-AND-HAND-OFF") == 1
    assert printed == 1


def test_successor_session_same_label_emits_its_own_diet_warn(tmp_path, capsys):
    """A successor reusing scratch+label still gets its first DIET-WARN."""
    pred = _write_session(tmp_path / "pred.jsonl", [PEAK_DIET_WARN])
    succ = _write_session(tmp_path / "succ.jsonl", [PEAK_DIET_WARN])
    assert spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(pred),
         "--allow-path", "--label", "same-seat"]
    ) == 0
    capsys.readouterr()
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(succ),
         "--allow-path", "--label", "same-seat"]
    )
    out = capsys.readouterr().out
    assert exit_code == 0
    assert _printed_kind_count(out, "DIET-WARN") == 1
    lines = _ledger_lines(tmp_path)
    warns = [ln for ln in lines if ln.split("\t")[1:2] == ["DIET-WARN"]]
    assert len(warns) == 2
    launches = [ln for ln in lines if ln.split("\t")[1:2] == ["launch"]]
    assert any("session=pred.jsonl" in ln for ln in launches)
    assert any("session=succ.jsonl" in ln for ln in launches)


def _grow(scratch, *samples, session="seat-a.jsonl", label="seat", **kwargs):
    """Record one launch per (HH:MM:SS, peak) sample, on a 1M lane seat's rails."""
    kwargs = {"limit": 360_000, "diet_limit": 260_000, **kwargs}
    lines = []
    for clock, peak in samples:
        lines += spawn_ledger.record_context(
            scratch, spawn_ledger.ContextReading(1, peak, peak), label=label,
            session_name=session, bound="self",
            timestamp=f"2026-12-30T{clock}Z", **kwargs,
        )
    return lines


def _growth(lines):
    """(time, trigger, session) of each GROWTH-WARN row."""
    rows = [line.split("\t") for line in lines]
    return [
        (f[0][11:19], f[3].removeprefix("trigger="), f[5].removeprefix("session="))
        for f in rows if f[1] == "GROWTH-WARN"
    ]


FAST_FILL = (
    ("17:35:31", 68201), ("17:36:02", 111383), ("17:36:32", 123027),
    ("17:37:03", 132687), ("17:37:33", 172526),
)


def test_growth_fast_fill_trips_rise_below_every_other_threshold(tmp_path):
    lines = _grow(tmp_path, *FAST_FILL)
    assert _growth(lines) == [("17:37:33", "rise", "seat-a.jsonl")]
    assert [line.split("\t")[1] for line in lines] == ["launch"] * 5 + ["GROWTH-WARN"]
    assert lines == _ledger_lines(tmp_path)
    assert lines[-1].split("\t")[2:] == [
        "seat", "trigger=rise", "peak=172526", "session=seat-a.jsonl",
        "context rose 104,325 tokens within 3 minutes: stop reading in your own "
        "thread; send the next look to a reader subagent; tell the director what "
        "filled you",
    ]


def test_growth_normal_takeover_does_not_trip(tmp_path):
    lines = _grow(
        tmp_path, ("17:00:00", 68000), ("17:00:30", 111000), ("17:01:00", 123000),
        ("17:01:30", 132000), ("17:04:00", 150000), ("17:07:00", 171000),
        ("17:10:00", 190000), ("17:13:00", 212000),
    )
    assert _growth(lines) == []


@pytest.mark.parametrize(
    "later, peak, trips",
    [
        ("17:03:00", 168_000, True),
        ("17:03:00", 167_999, False),
        ("17:03:01", 168_000, False),
    ],
)
def test_growth_rise_bounds(tmp_path, later, peak, trips):
    lines = _grow(tmp_path, ("17:00:00", 68_000), (later, peak))
    assert bool(_growth(lines)) is trips


def test_growth_slow_fill_trips_young_and_not_rise(tmp_path):
    lines = _grow(
        tmp_path, ("17:00:00", 68000), ("17:02:00", 110000), ("17:04:00", 150000),
        ("17:06:00", 180000), ("17:08:00", 205000), ("17:10:11", 232072),
    )
    assert _growth(lines) == [("17:10:11", "young", "seat-a.jsonl")]
    assert "context reached 232,072 tokens within 15 minutes" in lines[-1]


@pytest.mark.parametrize(
    "later, peak, trips",
    [
        ("17:15:00", 232_000, True),
        ("17:15:01", 232_000, False),
        ("17:15:00", 231_999, False),
    ],
)
def test_growth_young_bounds(tmp_path, later, peak, trips):
    lines = _grow(tmp_path, ("17:00:00", 200_000), (later, peak))
    assert _growth(lines) == ([(later, "young", "seat-a.jsonl")] if trips else [])


def test_growth_young_counts_from_the_first_row(tmp_path):
    lines = _grow(
        tmp_path, ("17:00:00", 200_000), ("17:14:00", 210_000), ("17:16:00", 240_000)
    )
    assert _growth(lines) == []


def test_growth_successor_is_not_measured_against_its_predecessor(tmp_path):
    _grow(tmp_path, ("17:00:00", 68000))
    lines = _grow(tmp_path, ("17:00:30", 175000), session="seat-b.jsonl")
    assert _growth(lines) == []


def test_growth_once_per_session_and_trigger_and_each_session_alone(tmp_path):
    first = _grow(
        tmp_path, ("17:00:00", 68000), ("17:01:00", 175000), ("17:02:00", 180000),
        ("17:02:30", 240000), ("17:03:00", 345000),
    )
    assert _growth(first) == [
        ("17:01:00", "rise", "seat-a.jsonl"),
        ("17:02:30", "young", "seat-a.jsonl"),
    ]
    # The successor trips each trigger on its own rows, the first one's marks aside.
    second = _grow(
        tmp_path, ("17:03:30", 70000), ("17:04:00", 240000), ("17:04:30", 241000),
        session="seat-b.jsonl",
    )
    assert _growth(second) == [
        ("17:04:00", "rise", "seat-b.jsonl"),
        ("17:04:00", "young", "seat-b.jsonl"),
    ]
    assert len(_growth(_ledger_lines(tmp_path))) == 4


def test_growth_rows_are_matched_by_session_whatever_the_label(tmp_path):
    """The watcher labels its rows by seat; the seat's own check may not."""
    _grow(tmp_path, ("17:00:00", 68000), label="fill-seat")
    lines = _grow(tmp_path, ("17:01:00", 175000), label="-")
    assert _growth(lines) == [("17:01:00", "rise", "seat-a.jsonl")]
    assert _growth(_grow(tmp_path, ("17:01:30", 176000), label="fill-seat")) == []


def test_growth_has_its_own_switch(tmp_path):
    """Directives off keeps the growth rows; growth off keeps the directives."""
    for name, switches, triggers, directives in (
        ("no-rails", {"directives": False}, ["rise", "young"], []),
        ("no-growth", {"growth": False}, [], ["STOP-AND-HAND-OFF"]),
    ):
        scratch = tmp_path / name
        scratch.mkdir()
        lines = _grow(
            scratch, ("17:00:00", 68000), ("17:01:00", 240000),
            limit=200_000, diet_limit=120_000, **switches,
        )
        assert [trigger for _, trigger, _ in _growth(lines)] == triggers, name
        kinds = [line.split("\t")[1] for line in lines]
        assert [k for k in kinds if k not in ("launch", "GROWTH-WARN")] == directives, name


@pytest.mark.parametrize("harness", ["claude", "omp"])
@pytest.mark.parametrize(
    "kind, extra, warns",
    [
        ("CHART", [], True),
        ("RETRO", [], True),
        ("CLOSE", [], True),
        ("DIRECTOR", [], True),
        ("CHART", ["--no-directives"], False),
        ("ROLL", ["--no-directives"], False),
    ],
)
def test_growth_reaches_a_kind_with_no_stop_threshold(
    tmp_path, monkeypatch, capsys, harness, kind, extra, warns
):
    """A first reading past 232,000 warns every kind, --no-directives aside."""
    if harness == "claude":
        transcript = tmp_path / "transcript.jsonl"
        transcript.write_text(_assistant_usage(240_000), encoding="utf-8")
        _install_claude_seat(tmp_path, monkeypatch, transcript)
        argv = _claude_context_args(tmp_path)
    else:
        argv = ["--scratch", str(tmp_path), "--session", str(FIXTURE_324), "--allow-path"]

    exit_code = spawn_ledger.main(argv + ["--kind", kind, *extra])

    assert exit_code == 0, capsys.readouterr().err
    kinds = [line.split("\t")[1] for line in _ledger_lines(tmp_path)]
    assert kinds == ["launch"] + (["GROWTH-WARN"] if warns else [])


def test_growth_row_follows_a_directive_and_outlives_its_repeat(tmp_path):
    """The directive's once-only early return does not drop a growth row."""
    first = _grow(tmp_path, ("17:00:00", 150000), diet_limit=120_000)
    assert [line.split("\t")[1] for line in first] == ["launch", "DIET-WARN"]
    second = _grow(tmp_path, ("17:01:00", 260000), diet_limit=120_000)
    assert [line.split("\t")[1] for line in second] == [
        "launch", "GROWTH-WARN", "GROWTH-WARN",
    ]


@pytest.mark.parametrize("current, expected", [(180_000, 0), (240_000, 3)])
def test_growth_warning_leaves_the_exit_code(
    tmp_path, monkeypatch, capsys, current, expected
):
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(_assistant_usage(current), encoding="utf-8")
    installed = _install_claude_seat(tmp_path, monkeypatch, transcript)
    codes = {}
    for name, seeded in (("quiet", False), ("warned", True)):
        scratch = tmp_path / name
        scratch.mkdir()
        if seeded:
            (scratch / "context.tsv").write_text(
                f"{spawn_ledger._now_iso()}\tlaunch\tseat\tturns=1\tcontext=68000\t"
                f"peak=68000\tbound=self\tsession={installed.name}\n",
                encoding="utf-8",
            )
        codes[name] = spawn_ledger.main(_claude_context_args(scratch))
        printed = _printed_kind_count(capsys.readouterr().out, "GROWTH-WARN")
        if seeded:
            assert printed >= 1
    assert codes == {"quiet": expected, "warned": expected}


def _assistant_usage(tokens, *blocks, at="2026-12-30T17:00:00.000Z"):
    return json.dumps({
        "type": "assistant", "timestamp": at,
        "message": {
            "role": "assistant", "content": list(blocks),
            "usage": {"input_tokens": tokens},
        },
    }) + "\n"


def _tool_record(tool_id, name, result, at, **extra):
    use = {"type": "tool_use", "id": tool_id, "name": name, "input": {}}
    done = {"type": "tool_result", "tool_use_id": tool_id, "content": result}
    return _assistant_usage(68000, use, at=at) + json.dumps({
        "type": "user", "timestamp": at, **extra,
        "message": {"role": "user", "content": [done]},
    }) + "\n"


def test_growth_warning_names_the_largest_tool_output_since_the_compared_row(
    tmp_path, monkeypatch, capsys
):
    now = spawn_ledger._now()
    stamp = "%Y-%m-%dT%H:%M:%S.000Z"
    before = (now - datetime.timedelta(seconds=120)).strftime(stamp)
    compared = (now - datetime.timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    after = (now - datetime.timedelta(seconds=30)).strftime(stamp)
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        _tool_record("t1", "Older", "o" * 9000, before)
        + _tool_record("t2", "Bash", "s" * 300, after)
        + _tool_record(
            "t3", "Read",
            [{"type": "text", "text": "q" * 700}, {"type": "text", "text": "r" * 500}],
            after,
        )
        + _tool_record("t4", "Sidechain", "z" * 8000, after, isSidechain=True)
        + _assistant_usage(175000, at=after),
        encoding="utf-8",
    )
    installed = _install_claude_seat(tmp_path, monkeypatch, transcript)
    (tmp_path / "context.tsv").write_text(
        f"{compared}\tlaunch\tseat\tturns=1\tcontext=68000\tpeak=68000\t"
        f"bound=self\tsession={installed.name}\n",
        encoding="utf-8",
    )
    spawn_ledger.main(_claude_context_args(tmp_path))
    capsys.readouterr()
    warning = _ledger_lines(tmp_path)[-1].split("\t")
    assert warning[1] == "GROWTH-WARN"
    assert warning[-1].endswith(
        "what filled you; largest tool output since then: Read, 1,200 characters"
    )
    assert "qqq" not in (tmp_path / "context.tsv").read_text(encoding="utf-8")


def test_truncated_directive_tail_prints_warning_on_its_own_line(tmp_path, capsys):
    """A truncated final directive row does not suppress or fuse the warning."""
    session = _write_session(tmp_path / "seat.jsonl", [PEAK_DIET_WARN])
    (tmp_path / "context.tsv").write_bytes(
        b"2026-01-01T00:00:00Z\tlaunch\tsame-seat\tturns=1\tcontext=148203\t"
        b"peak=148203\tbound=self\tsession=seat.jsonl\n"
        b"2026-01-01T00:00:01Z\tDIET-WARN\tsame-seat"
    )
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(session),
         "--allow-path", "--label", "same-seat"]
    )
    out = capsys.readouterr().out
    assert exit_code == 0
    assert _printed_kind_count(out, "DIET-WARN") == 1
    raw = (tmp_path / "context.tsv").read_bytes()
    assert raw.endswith(b"\n")
    text = raw.decode("utf-8")
    assert "same-seat2026-" not in text
    physical = text.split("\n")[:-1]
    assert physical[1] == "2026-01-01T00:00:01Z\tDIET-WARN\tsame-seat"
    assert physical[2].split("\t")[1] == "launch"
    warn = physical[3].split("\t")
    assert warn[1] == "DIET-WARN"
    assert len(warn) == 6


def test_unterminated_complete_directive_does_not_suppress_warning(tmp_path, capsys):
    """A 6-field DIET-WARN tail without a newline is not prior state."""
    session = _write_session(tmp_path / "seat.jsonl", [PEAK_DIET_WARN])
    (tmp_path / "context.tsv").write_bytes(
        b"2026-01-01T00:00:00Z\tlaunch\tsame-seat\tturns=1\tcontext=148203\t"
        b"peak=148203\tbound=self\tsession=seat.jsonl\n"
        b"2026-01-01T00:00:01Z\tDIET-WARN\tsame-seat\tpeak=148203\t"
        b"limit=120000\tseat context diet warning: peak crossed 120,000 tokens"
    )
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(session),
         "--allow-path", "--label", "same-seat"]
    )
    out = capsys.readouterr().out
    assert exit_code == 0
    assert _printed_kind_count(out, "DIET-WARN") == 1
    raw = (tmp_path / "context.tsv").read_bytes()
    assert raw.endswith(b"\n")
    physical = raw.decode("utf-8").split("\n")[:-1]
    assert physical[1].startswith("2026-01-01T00:00:01Z\tDIET-WARN\tsame-seat\t")
    assert physical[2].split("\t")[1] == "launch"
    warn = physical[3].split("\t")
    assert warn[1] == "DIET-WARN"
    assert len(warn) == 6


def test_fifo_context_tsv_is_refused_without_hanging(tmp_path):
    """A FIFO ledger is refused promptly instead of hanging the poll."""
    import io
    from contextlib import redirect_stderr

    os.mkfifo(tmp_path / "context.tsv")
    result = {}

    def run():
        buf = io.StringIO()
        with redirect_stderr(buf):
            result["rc"] = spawn_ledger.main(
                ["--scratch", str(tmp_path), "--session", str(FIXTURE_DIET_WARN),
                 "--allow-path", "--label", "fifo-seat"]
            )
        result["err"] = buf.getvalue()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(2)
    assert not thread.is_alive(), "poll hung on a FIFO context.tsv"
    assert result.get("rc") == 2
    assert "not a regular file" in result.get("err", "")


def test_appendable_unreadable_ledger_still_prints_diet_warn(tmp_path, capsys):
    """Mode 0200 (appendable, unreadable) still writes the due DIET-WARN."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return
    session = _write_session(tmp_path / "seat.jsonl", [PEAK_DIET_WARN])
    ledger = tmp_path / "context.tsv"
    ledger.write_bytes(b"")
    os.chmod(ledger, 0o200)
    try:
        exit_code = spawn_ledger.main(
            ["--scratch", str(tmp_path), "--session", str(session),
             "--allow-path", "--label", "write-only-seat"]
        )
        captured = capsys.readouterr()
    finally:
        os.chmod(ledger, 0o644)
    assert exit_code == 0, captured.err
    assert _printed_kind_count(captured.out, "DIET-WARN") == 1
    kinds = _directive_kinds(_ledger_lines(tmp_path))
    assert kinds.count("launch") == 1
    assert kinds.count("DIET-WARN") == 1


def test_unreadable_ledger_with_unterminated_tail_is_not_fused(tmp_path, capsys):
    """Mode 0200 over an unterminated last row: the new launch starts its own line."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return
    session = _write_session(tmp_path / "seat.jsonl", [PEAK_DIET_WARN])
    ledger = tmp_path / "context.tsv"
    prior = (
        b"2026-01-01T00:00:00Z\tlaunch\told-seat\tturns=1\tcontext=1\t"
        b"peak=1\tbound=self\tsession=old.jsonl"
    )
    ledger.write_bytes(prior)
    os.chmod(ledger, 0o200)
    try:
        exit_code = spawn_ledger.main(
            ["--scratch", str(tmp_path), "--session", str(session),
             "--allow-path", "--label", "write-only-seat"]
        )
        captured = capsys.readouterr()
    finally:
        os.chmod(ledger, 0o644)
    assert exit_code == 0, captured.err
    raw = ledger.read_bytes()
    assert raw.startswith(prior + b"\n"), "the new launch fused into the prior row"
    assert raw.endswith(b"\n")
    physical = [ln for ln in raw.decode("utf-8").split("\n") if ln]
    assert physical[0] == prior.decode("utf-8")
    assert physical[1].split("\t")[1] == "launch"
    assert physical[1].split("\t")[2] == "write-only-seat"
    assert _directive_kinds(physical).count("launch") == 2
    assert _printed_kind_count(captured.out, "DIET-WARN") == 1


def test_readable_terminated_ledger_gets_no_blank_separator(tmp_path, capsys):
    """A readable ledger that already ends in a newline gets no blank line."""
    session = _write_session(tmp_path / "seat.jsonl", [PEAK_DIET_WARN])
    ledger = tmp_path / "context.tsv"
    prior = (
        b"2026-01-01T00:00:00Z\tlaunch\told-seat\tturns=1\tcontext=1\t"
        b"peak=1\tbound=self\tsession=old.jsonl\n"
    )
    ledger.write_bytes(prior)
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(session),
         "--allow-path", "--label", "readable-seat"]
    )
    captured = capsys.readouterr()
    assert exit_code == 0, captured.err
    raw = ledger.read_bytes()
    assert raw.startswith(prior)
    assert b"\n\n" not in raw


def test_fifo_swap_after_lstat_is_refused_without_hanging(tmp_path, monkeypatch):
    """A regular→FIFO swap after lstat is refused without hanging the poll."""
    import io
    from contextlib import redirect_stderr

    ledger = tmp_path / "context.tsv"
    ledger.write_bytes(b"")
    original_lstat = Path.lstat
    swapped = False

    def lstat_and_maybe_swap(self):
        nonlocal swapped
        result = original_lstat(self)
        if (
            not swapped
            and self.name == spawn_ledger.LEDGER_NAME
            and stat.S_ISREG(result.st_mode)
        ):
            swapped = True
            os.unlink(self)
            os.mkfifo(self)
        return result

    monkeypatch.setattr(Path, "lstat", lstat_and_maybe_swap)
    result = {}

    def run():
        buf = io.StringIO()
        with redirect_stderr(buf):
            result["rc"] = spawn_ledger.main(
                ["--scratch", str(tmp_path), "--session", str(FIXTURE_DIET_WARN),
                 "--allow-path", "--label", "fifo-swap-seat"]
            )
        result["err"] = buf.getvalue()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(2)
    assert swapped
    assert not thread.is_alive(), "poll hung on a FIFO swapped in after lstat"
    assert result.get("rc") == 2
    assert "refusing" in result.get("err", "")


def _swap_in_fifo_after_lstat(monkeypatch, target, mode=0o600):
    """Replace `target` with a FIFO right after its first regular-file lstat.

    Models the real race: the guard sees a regular file, then the name is
    swapped before the open. Returns a dict whose `swapped` flag records
    that the swap happened.
    """
    original_lstat = Path.lstat
    state = {"swapped": False}

    def lstat_and_maybe_swap(self):
        result = original_lstat(self)
        if (
            not state["swapped"]
            and self == target
            and stat.S_ISREG(result.st_mode)
        ):
            state["swapped"] = True
            os.unlink(self)
            os.mkfifo(self, mode)
        return result

    monkeypatch.setattr(Path, "lstat", lstat_and_maybe_swap)
    return state


def _call_with_hard_timeout(fn, fifo, seconds=2.0):
    """Run `fn` in a daemon thread; report (hung, raised).

    A hang fails the caller's assertion instead of hanging the suite. If the
    call is still blocked after the deadline, the FIFO is opened for reading
    so the blocked writer open returns and the thread can finish.
    """
    outcome = {"raised": None}

    def run():
        try:
            fn()
        except BaseException as exc:  # recorded and asserted on by the caller
            outcome["raised"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    hung = thread.is_alive()
    if hung:
        os.chmod(fifo, 0o600)
        release = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        try:
            thread.join(5)
        finally:
            os.close(release)
    return hung, outcome["raised"]


def test_atomic_append_fifo_swap_after_lstat_is_refused_without_hanging(
    tmp_path, monkeypatch
):
    """`_atomic_append`'s O_WRONLY open must not block on a swapped-in FIFO.

    O_WRONLY on a FIFO with no reader blocks forever unless the open carries
    O_NONBLOCK (then it fails ENXIO and is refused). This is the open the
    spawn ledger and the record_context permission fallback both go through.
    """
    target = tmp_path / "context.tsv"
    target.write_bytes(b"")
    state = _swap_in_fifo_after_lstat(monkeypatch, target)

    hung, raised = _call_with_hard_timeout(
        lambda: spawn_ledger._atomic_append(target, b"row\n"), target
    )

    assert state["swapped"]
    assert not hung, "_atomic_append hung opening a FIFO swapped in after lstat"
    assert isinstance(raised, spawn_ledger.LedgerRefusal), raised
    assert "refusing" in str(raised)
    assert stat.S_ISFIFO(os.lstat(target).st_mode)


def test_record_context_permission_fallback_refuses_swapped_fifo_without_hanging(
    tmp_path, monkeypatch
):
    """The record_context append-only fallback must not block on a FIFO.

    A mode-0200 ledger is swapped for a mode-0200 FIFO after the lstat: the
    read-write open is denied by permissions, so record_context retries with
    O_WRONLY, which blocks on a reader-less FIFO unless it is O_NONBLOCK.
    """
    target = tmp_path / "context.tsv"
    target.write_bytes(b"")
    os.chmod(target, 0o200)
    state = _swap_in_fifo_after_lstat(monkeypatch, target, mode=0o200)

    hung, raised = _call_with_hard_timeout(
        lambda: spawn_ledger.record_context(
            tmp_path,
            spawn_ledger.ContextReading(1, 42, 42),
            label="fifo-fallback-seat",
            session_name="seat.jsonl",
        ),
        target,
    )

    assert state["swapped"]
    assert not hung, "record_context hung opening a FIFO in the permission fallback"
    assert isinstance(raised, spawn_ledger.LedgerRefusal), raised
    assert "refusing" in str(raised)
    assert stat.S_ISFIFO(os.lstat(target).st_mode)


def test_diet_warn_decision_waits_on_ledger_lock(tmp_path):
    """The once-per-state decision is made under the ledger lock.

    A poll blocked on LOCK_EX must see a DIET-WARN written before unlock
    and not emit a second one from a stale pre-lock read.
    """
    session = _write_session(tmp_path / "seat.jsonl", [PEAK_DIET_WARN])
    ledger = tmp_path / "context.tsv"
    ledger.write_bytes(b"")
    seed = (
        "2026-01-01T00:00:00Z\tlaunch\tlock-seat\tturns=3\tcontext=148203\t"
        "peak=148203\tbound=self\tsession=seat.jsonl\n"
        "2026-01-01T00:00:00Z\tDIET-WARN\tlock-seat\tpeak=148203\t"
        "limit=120000\tseat context diet warning: peak crossed 120,000 tokens\n"
    )
    argv = [
        "--scratch", str(tmp_path),
        "--session", str(session),
        "--allow-path",
        "--label", "lock-seat",
    ]
    code = (
        "import spawn_ledger, sys\n"
        f"sys.exit(spawn_ledger.main({argv!r}))\n"
    )
    env = os.environ.copy()
    skill_dir = str(Path(spawn_ledger.__file__).resolve().parent)
    env["PYTHONPATH"] = skill_dir + os.pathsep + env.get("PYTHONPATH", "")
    with ledger.open("r+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        process = subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=1.0)
            handle.write(seed.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
        stdout, stderr = process.communicate(timeout=10)
    assert process.returncode == 0, stderr
    kinds = _directive_kinds(_ledger_lines(tmp_path))
    assert kinds.count("DIET-WARN") == 1
    assert _printed_kind_count(stdout, "DIET-WARN") == 0


@pytest.mark.parametrize("wrap_args", [[], ["--wrap-tokens", "300000"]])
def test_roll_1m_diet_warning_uses_wrap_minus_40000(
    tmp_path, capsys, wrap_args, monkeypatch
):
    monkeypatch.delenv("LAUNCH_SEAT_STOP_TOKENS", raising=False)
    under = tmp_path / "under"
    under.mkdir()
    under_session = _write_session(under / "session.jsonl", [155_000])
    args = [
        "--scratch", str(under), "--session", str(under_session),
        "--allow-path", "--model", "claude-opus-5-5", "--kind", "ROLL",
        *wrap_args,
    ]
    assert spawn_ledger.main(args) == 0
    capsys.readouterr()
    assert "DIET-WARN" not in "\n".join(_ledger_lines(under))

    over = tmp_path / "over"
    over.mkdir()
    over_session = _write_session(over / "session.jsonl", [260_001])
    args[1] = str(over)
    args[3] = str(over_session)
    assert spawn_ledger.main(args) == 0
    out = capsys.readouterr().out
    warning = _ledger_lines(over)[1]
    assert "limit=260000" in warning
    assert "peak crossed 260,000 tokens" in warning
    assert "DIET-WARN" in out


def test_standard_diet_warning_keeps_120000_limit(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("LAUNCH_SEAT_STOP_TOKENS", raising=False)
    session = _write_session(tmp_path / "session.jsonl", [120_001])
    assert spawn_ledger.main(
        [
            "--scratch", str(tmp_path), "--session", str(session),
            "--allow-path", "--model", "claude-opus-5", "--kind", "ROLL",
        ]
    ) == 0
    capsys.readouterr()
    warning = _ledger_lines(tmp_path)[1]
    assert "limit=120000" in warning
    assert "peak crossed 120,000 tokens" in warning


def test_continuation_diet_warning_uses_wrap_minus_40000(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.delenv("LAUNCH_SEAT_STOP_TOKENS", raising=False)
    under = tmp_path / "under"
    under.mkdir()
    under_session = _write_session(under / "session.jsonl", [259_999])
    args = [
        "--scratch", str(under), "--session", str(under_session),
        "--allow-path", "--model", "claude-opus-5-5", "--kind", "continuation",
    ]
    assert spawn_ledger.main(args) == 0
    capsys.readouterr()
    assert "DIET-WARN" not in "\n".join(_ledger_lines(under))

    at_limit = tmp_path / "at-limit"
    at_limit.mkdir()
    at_limit_session = _write_session(at_limit / "session.jsonl", [260_000])
    args[1] = str(at_limit)
    args[3] = str(at_limit_session)
    assert spawn_ledger.main(args) == 0
    warning = _ledger_lines(at_limit)[1]
    assert "limit=260000" in warning
    assert "peak crossed 260,000 tokens" in warning


def test_exactly_one_hundred_twenty_thousand_is_diet_warn(
    tmp_path, capsys, monkeypatch
):
    """The warning begins at the resolved diet limit."""
    monkeypatch.delenv("LAUNCH_SEAT_STOP_TOKENS", raising=False)
    session = _write_session(tmp_path / "at-diet-limit.jsonl", [119_000, 120_000])
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(session), "--allow-path"]
    )
    capsys.readouterr()
    assert exit_code == 0
    assert "DIET-WARN" in "\n".join(_ledger_lines(tmp_path))


def test_exactly_two_hundred_thousand_is_not_a_crossing(tmp_path, capsys):
    """The boundary is exclusive: 200,000 is the window, not an overrun."""
    session = _write_session(tmp_path / "at-limit.jsonl", [199_000, 200_000])
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(session), "--allow-path"]
    )
    capsys.readouterr()
    assert exit_code == 0
    assert "STOP-AND-HAND-OFF" not in "\n".join(_ledger_lines(tmp_path))

    session = _write_session(tmp_path / "over-limit.jsonl", [200_001])
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(session), "--allow-path"]
    )
    capsys.readouterr()
    assert exit_code == 3
    assert "STOP-AND-HAND-OFF" in "\n".join(_ledger_lines(tmp_path))


def test_each_launch_appends_one_more_line(tmp_path, capsys):
    """One line per launch — the ledger is a history, not a snapshot."""
    for _ in range(3):
        spawn_ledger.main(
            ["--scratch", str(tmp_path), "--session", str(FIXTURE_UNDER),
             "--allow-path"]
        )
    capsys.readouterr()
    assert len(_ledger_lines(tmp_path)) == 3


def test_a_label_with_tabs_and_newlines_stays_one_line(tmp_path, capsys):
    """A free-text label must not be able to forge extra ledger lines."""
    spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_UNDER),
         "--allow-path", "--label", "row\tCO3\nSTOP-AND-HAND-OFF"]
    )
    capsys.readouterr()
    lines = _ledger_lines(tmp_path)
    assert len(lines) == 1
    assert "row CO3 STOP-AND-HAND-OFF" in lines[0]


def test_missing_scratch_dir_is_refused(tmp_path, capsys):
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path / "nope"), "--session", str(FIXTURE_UNDER),
         "--allow-path"]
    )
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "scratch" in err


def test_missing_session_file_exits_one(tmp_path, capsys):
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(tmp_path / "gone.jsonl"),
         "--allow-path"]
    )
    err = capsys.readouterr().err
    assert exit_code == 1
    assert "no such file" in err


# ---------------------------------------------------------------------------
# Path guard (CM9's D1/D3) — the same guard omp_error_ledger.py carries
# ---------------------------------------------------------------------------

def _refusal_reason(home: Path) -> str:
    """The refusal names the sessions root the code resolved, not a literal home path."""
    return f"refusing path not under {home}/.omp/agent/sessions: "


def _run(session: Path, scratch: Path, *, allow_path: bool = False,
         env: dict | None = None) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(SCRIPT), "--scratch", str(scratch),
           "--session", str(session)]
    if allow_path:
        cmd.append("--allow-path")
    return subprocess.run(cmd, check=False, capture_output=True, text=True, env=env)


def test_refuses_session_path_outside_sessions_dir_without_allow_path(tmp_path):
    """A stdout event stream handed over in place of the session file is the
    failure this guard exists to catch (SWEEP #325)."""
    outsider = tmp_path / "stdout-event-stream.jsonl"
    outsider.write_text("{}\n", encoding="utf-8")
    result = _run(outsider, tmp_path)
    assert result.returncode == 2
    assert f"{_refusal_reason(Path.home())}{outsider}" in result.stderr, result.stderr
    assert "~" + "/.omp" not in result.stderr, result.stderr
    assert not (tmp_path / "context.tsv").exists()


def test_accepts_path_under_configured_sessions_dir(tmp_path):
    """Hermetic accept branch: HOME is patched in the child's env to a scratch
    tree — never the real account home."""
    fake_home = tmp_path / "fake-home"
    sessions = fake_home / ".omp" / "agent" / "sessions" / "-redacted"
    sessions.mkdir(parents=True)
    env = {**os.environ, "HOME": str(fake_home)}
    session = _write_session(sessions / "seat.jsonl", [12_000, 34_000])

    result = _run(session, tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    lines = _ledger_lines(tmp_path)
    assert len(lines) == 1
    assert "peak=34000" in lines[0]


def test_refuses_symlink_under_sessions_dir_whose_target_is_outside(tmp_path):
    """Containment is enforced on the RESOLVED path, not the path's shape."""
    fake_home = tmp_path / "fake-home"
    sessions = fake_home / ".omp" / "agent" / "sessions" / "-redacted"
    sessions.mkdir(parents=True)
    env = {**os.environ, "HOME": str(fake_home)}

    outside_target = tmp_path / "elsewhere" / "outside.jsonl"
    outside_target.parent.mkdir(parents=True)
    _write_session(outside_target, [10])

    link = sessions / "escape.jsonl"
    link.symlink_to(outside_target)

    result = _run(link, tmp_path, env=env)
    assert result.returncode == 2, result.stderr
    assert f"{_refusal_reason(fake_home)}{link}" in result.stderr, result.stderr
    assert "~" + "/.omp" not in result.stderr, result.stderr


def test_crossing_exit_code_survives_the_process_boundary(tmp_path):
    """Exit 3 is the seat-facing contract: `spawn_ledger.py … && <launch>`
    must not launch after a crossing."""
    result = _run(FIXTURE_324, tmp_path, allow_path=True)
    assert result.returncode == 3, result.stderr
    assert "STOP-AND-HAND-OFF" in result.stdout


# ---------------------------------------------------------------------------
# Write target — the ledger is appended to, never through
# ---------------------------------------------------------------------------


def test_a_symlinked_context_tsv_is_refused_and_the_target_untouched(
    tmp_path, capsys
):
    """A pre-existing `context.tsv` symlink must not be followed.

    Appending through it would write the seat's counters into whatever the
    link points at — the D7 scratch dir has no fixed root, so the link is the
    door that has to be shut.
    """
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("PRE-EXISTING CONTENT\n", encoding="utf-8")
    (scratch / "context.tsv").symlink_to(victim)

    exit_code = spawn_ledger.main(
        ["--scratch", str(scratch), "--session", str(FIXTURE_UNDER), "--allow-path"]
    )
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "symlink" in err
    assert victim.read_text(encoding="utf-8") == "PRE-EXISTING CONTENT\n"


def test_a_context_tsv_that_is_not_a_regular_file_is_refused(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "context.tsv").mkdir()
    exit_code = spawn_ledger.main(
        ["--scratch", str(scratch), "--session", str(FIXTURE_UNDER), "--allow-path"]
    )
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "not a regular file" in err


def test_a_repo_root_is_not_a_scratch_dir(tmp_path, capsys):
    """D7 keeps its premise — a sitting scratch dir has no fixed root — but a
    checkout is never one of them."""
    scratch = tmp_path / "some-repo"
    (scratch / ".git").mkdir(parents=True)
    exit_code = spawn_ledger.main(
        ["--scratch", str(scratch), "--session", str(FIXTURE_UNDER), "--allow-path"]
    )
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "scratch" in err
    assert not (scratch / "context.tsv").exists()


def test_home_and_the_filesystem_root_are_not_scratch_dirs(tmp_path):
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    env = {**os.environ, "HOME": str(fake_home)}
    for target in (str(fake_home), "/"):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--scratch", target,
             "--session", str(FIXTURE_UNDER), "--allow-path"],
            check=False, capture_output=True, text=True, env=env,
        )
        assert result.returncode == 2, (target, result.stdout, result.stderr)
        assert "scratch" in result.stderr, (target, result.stderr)
    assert not (fake_home / "context.tsv").exists()


# ---------------------------------------------------------------------------
# Identity — the helper measures the CALLER'S OWN session, not a chosen one
# ---------------------------------------------------------------------------


def _seat(
    tmp_path,
    *,
    prompts,
    cwd_name="seat-cwd",
    session_name=f"2026-09-22T15-11-11-226Z_{OMP_SESSION_A}.jsonl",
    with_title_record=False,
):
    """A fake HOME whose sessions root holds one session recorded for `cwd`.

    `with_title_record=True` builds the OMP 18.1.14 shape (title record on
    line 1, session record on line 2, CV9); the `cwd` patch lands on whichever
    line actually carries the `session` record.
    """
    fake_home = tmp_path / "fake-home"
    cwd = tmp_path / cwd_name
    cwd.mkdir(parents=True, exist_ok=True)
    sessions = fake_home / ".omp" / "agent" / "sessions" / "-seat"
    sessions.mkdir(parents=True, exist_ok=True)
    path = sessions / session_name
    _write_session(path, prompts, with_title_record=with_title_record)
    lines = path.read_text(encoding="utf-8").splitlines()
    session_idx = 1 if with_title_record else 0
    head = json.loads(lines[session_idx])
    head["cwd"] = str(cwd)
    lines[session_idx] = json.dumps(head)
    path.write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
    return fake_home, cwd, path


def _run_in(cwd: Path, home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        check=False, capture_output=True, text=True,
        cwd=str(cwd), env={**os.environ, "HOME": str(home)},
    )




def test_pointing_at_a_session_that_is_not_the_callers_own_is_refused(tmp_path):
    """The self-certification dodge: a seat over 200k points the helper at an
    older, emptier session under the same root and records `peak=900`."""
    home, cwd, _own = _seat(tmp_path, prompts=[11_000, 240_000])
    stale = home / ".omp" / "agent" / "sessions" / "-other"
    stale.mkdir(parents=True)
    other = _write_session(stale / "old.jsonl", [900])
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    result = _run_in(cwd, home, "--scratch", str(scratch), "--session", str(other))
    assert result.returncode == 2, result.stdout
    assert "own session" in result.stderr, result.stderr
    assert not (scratch / "context.tsv").exists()


def test_pointing_at_the_callers_own_session_is_accepted_as_bound_match(tmp_path):
    home, cwd, own = _seat(tmp_path, prompts=[11_000, 42_000])
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result = _run_in(cwd, home, "--scratch", str(scratch), "--session", str(own))
    assert result.returncode == 0, result.stderr
    assert "bound=match" in _ledger_lines(scratch)[0]


def test_an_unidentifiable_seat_records_bound_unverified_and_warns(tmp_path):
    """When no session names this cwd there is nothing to bind to. The reading
    is still taken, but it is marked `unverified` and the seat is told at the
    launch that the close will refuse it — not left to find out at the close."""
    home, _cwd, own = _seat(tmp_path, prompts=[11_000, 42_000])
    elsewhere = tmp_path / "not-a-seat-cwd"
    elsewhere.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    result = _run_in(elsewhere, home, "--scratch", str(scratch), "--session", str(own))
    assert result.returncode == 0, result.stderr
    assert "bound=unverified" in _ledger_lines(scratch)[0]
    assert "WARNING" in result.stderr
    assert "refuse" in result.stderr




def test_allow_path_records_unverified(tmp_path, capsys):
    """`--allow-path` is the fixture escape; it cannot also buy a bound
    reading, or it would be the dodge with a flag on it."""
    spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_UNDER), "--allow-path"]
    )
    capsys.readouterr()
    assert "bound=unverified" in _ledger_lines(tmp_path)[0]




def test_an_unmatched_transcript_beyond_the_scan_bound_still_warns_when_named_explicitly(
    tmp_path,
):
    """The same beyond-the-bound file, passed explicitly via `--session`
    instead of relying on default resolution, still hits the existing
    `bound=unverified` + warning path unchanged — CV9 touches only how the
    seat's OWN transcript is identified by default, not the fallback for a
    file that cannot be identified at all."""
    fake_home = tmp_path / "fake-home"
    cwd = tmp_path / "seat-cwd"
    cwd.mkdir(parents=True)
    sessions = fake_home / ".omp" / "agent" / "sessions" / "-seat"
    sessions.mkdir(parents=True)
    path = sessions / "seat.jsonl"
    filler = [json.dumps({"type": "message", "id": f"junk{i}"}) for i in range(20)]
    session_record = json.dumps(
        {
            "type": "session",
            "version": 3,
            "id": "redacted",
            "timestamp": "2026-09-08T04:00:00.000Z",
            "cwd": str(cwd),
            "title": "REDACTED",
        }
    )
    path.write_text(
        "".join(ln + "\n" for ln in filler) + session_record + "\n",
        encoding="utf-8",
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    result = _run_in(
        cwd, fake_home, "--scratch", str(scratch), "--session", str(path)
    )
    assert result.returncode == 0, result.stderr
    assert "bound=unverified" in _ledger_lines(scratch)[0]
    assert "WARNING" in result.stderr
    assert "refuse" in result.stderr


# ---------------------------------------------------------------------------
# Atomic spawns.tsv append seam (CV11) — append_spawn_line(scratch, line)
# ---------------------------------------------------------------------------
#
# The #358 CU1-sonnet-r1 / CU1-codex-r1 collision: two seats' by-hand
# `printf ... >> spawns.tsv` interleaved into one garbled row. `main()` used
# to have no path for this at all — the by-hand printf lived entirely in the
# seat's own shell. `append_spawn_line` / `--spawn-line` is the fix; these
# tests exercise it as the interface a caller (or a test) can see: what lands
# in `spawns.tsv`, not how the lock is taken.


def _spawns_lines(scratch: Path) -> list[str]:
    path = scratch / "spawns.tsv"
    if not path.is_file():
        return []
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def test_append_spawn_line_writes_one_intact_line(tmp_path):
    line = "2026-09-15T00:00:00Z\tCV11-builder\tclaude-sonnet-5-5\tkind=build\t-"
    spawn_ledger.append_spawn_line(tmp_path, line)
    lines = _spawns_lines(tmp_path)
    assert lines == [line]


def test_append_spawn_line_each_call_appends_one_more_line(tmp_path):
    for i in range(3):
        spawn_ledger.append_spawn_line(tmp_path, f"row{i}\tlabel\tmodel\tkind=x\t-")
    assert len(_spawns_lines(tmp_path)) == 3


def test_append_spawn_line_collapses_embedded_newline_but_keeps_tabs(tmp_path):
    """A forged embedded newline must not become two physical lines; the
    tab field separators the caller built the line with must survive."""
    spawn_ledger.append_spawn_line(tmp_path, "ts\tlabel\nEXTRA-ROW\tmodel\tkind=x\t-")
    lines = _spawns_lines(tmp_path)
    assert len(lines) == 1
    assert lines[0] == "ts\tlabel EXTRA-ROW\tmodel\tkind=x\t-"


def test_append_spawn_line_refuses_a_symlinked_spawns_tsv(tmp_path):
    """Mirrors `append_ledger`'s existing symlink refusal (context.tsv):
    appended TO, never THROUGH, for spawns.tsv too."""
    victim = tmp_path / "victim.txt"
    victim.write_text("PRE-EXISTING CONTENT\n", encoding="utf-8")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").symlink_to(victim)

    with pytest.raises(spawn_ledger.LedgerRefusal, match="symlink"):
        spawn_ledger.append_spawn_line(scratch, "ts\tlabel\tmodel\tkind=x\t-")
    assert victim.read_text(encoding="utf-8") == "PRE-EXISTING CONTENT\n"


# ---------------------------------------------------------------------------
# The same seam through the CLI — main(argv, --spawn-line=...)
# ---------------------------------------------------------------------------


def test_cli_spawn_line_appends_and_exits_zero(tmp_path, capsys):
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--spawn-line",
         "ts\tCV11-builder\tclaude-sonnet-5-5\tkind=build\t-"]
    )
    capsys.readouterr()
    assert exit_code == 0
    assert _spawns_lines(tmp_path) == [
        "ts\tCV11-builder\tclaude-sonnet-5-5\tkind=build\t-\tparent=unknown"
    ]
    # --spawn-line is standalone: no context.tsv line is written alongside it.
    assert not (tmp_path / "context.tsv").exists()


def test_cli_spawn_line_ignores_session_and_label(tmp_path, capsys):
    """When --spawn-line is given, --session/--label/--allow-path are inert —
    only the one spawns.tsv line is written."""
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_UNDER),
         "--allow-path", "--label", "ignored", "--spawn-line", "ts\ta\tb\tkind=x\t-"]
    )
    capsys.readouterr()
    assert exit_code == 0
    assert _spawns_lines(tmp_path) == ["ts\ta\tb\tkind=x\t-\tparent=unknown"]
    assert not (tmp_path / "context.tsv").exists()


def test_cli_spawn_line_refuses_missing_scratch_dir(tmp_path, capsys):
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path / "nope"), "--spawn-line", "ts\ta\tb\tkind=x\t-"]
    )
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "scratch" in err


def test_cli_spawn_line_refuses_home_and_repo_root_as_scratch(tmp_path, capsys):
    """`check_scratch_dir` applies to --spawn-line the same as the
    context-ledger path: HOME and a checkout are never a scratch dir."""
    scratch = tmp_path / "some-repo"
    (scratch / ".git").mkdir(parents=True)
    exit_code = spawn_ledger.main(
        ["--scratch", str(scratch), "--spawn-line", "ts\ta\tb\tkind=x\t-"]
    )
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "scratch" in err
    assert not (scratch / "spawns.tsv").exists()


def test_cli_spawn_line_refuses_symlinked_spawns_tsv(tmp_path, capsys):
    victim = tmp_path / "victim.txt"
    victim.write_text("PRE-EXISTING CONTENT\n", encoding="utf-8")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").symlink_to(victim)

    exit_code = spawn_ledger.main(
        ["--scratch", str(scratch), "--spawn-line", "ts\ta\tb\tkind=x\t-"]
    )
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "symlink" in err
    assert victim.read_text(encoding="utf-8") == "PRE-EXISTING CONTENT\n"


# ---------------------------------------------------------------------------
# Concurrent-append fixture — the real observable this row exists for
# ---------------------------------------------------------------------------
#
# Two genuinely separate OS processes (not threads, not a fork sharing one
# fd table) each append N=200 lines through `append_spawn_line`, with no
# coordination between them beyond the file itself. The observable: every
# one of the 2N resulting lines is intact (exactly 3 tab-separated fields,
# its own (label, seq) marker readable back out), and no line is lost,
# duplicated, or torn. This is the #358 collision, reproduced under load and
# closed.


def _spawn_appender_code(skill_dir: Path, scratch: Path, label: str, n: int) -> str:
    """A tiny standalone script run as its own `python3` process: import
    `spawn_ledger` the same way `conftest.py` makes it importable for this
    suite, then append N lines with no lock of its own — only the one
    `append_spawn_line` already takes."""
    return (
        "import sys\n"
        f"sys.path.insert(0, {json.dumps(str(skill_dir))})\n"
        "from pathlib import Path\n"
        "import spawn_ledger\n"
        f"scratch = Path({json.dumps(str(scratch))})\n"
        f"label = {json.dumps(label)}\n"
        f"n = {n}\n"
        "for seq in range(n):\n"
        "    line = '\\t'.join([label, str(seq), 'payload-' + label + '-' + str(seq)])\n"
        "    spawn_ledger.append_spawn_line(scratch, line)\n"
    )


def _spawn_appender(scratch: Path, label: str, n: int) -> subprocess.Popen:
    code = _spawn_appender_code(SCRIPT.parent, scratch, label, n)
    return subprocess.Popen([sys.executable, "-c", code])


def _run_concurrent_append_fixture(tmp_path: Path, n: int = 200) -> None:
    p1 = _spawn_appender(tmp_path, "A", n)
    p2 = _spawn_appender(tmp_path, "B", n)
    r1 = p1.wait(timeout=60)
    r2 = p2.wait(timeout=60)
    assert r1 == 0, "process A exited non-zero"
    assert r2 == 0, "process B exited non-zero"

    raw = (tmp_path / "spawns.tsv").read_text(encoding="utf-8")
    assert raw.endswith("\n"), "no partial (unterminated) final line"
    physical_lines = raw.split("\n")[:-1]
    assert len(physical_lines) == 2 * n, (
        f"expected {2 * n} lines, got {len(physical_lines)} — a line was "
        "lost, duplicated, or torn into/out of another"
    )

    seen: dict[str, set[int]] = {"A": set(), "B": set()}
    for line in physical_lines:
        fields = line.split("\t")
        assert len(fields) == 3, f"garbled line (wrong field count): {line!r}"
        label, seq_str, payload = fields
        assert label in ("A", "B"), f"garbled line (bad label): {line!r}"
        assert seq_str.isdigit(), f"garbled line (torn numeric field): {line!r}"
        seq = int(seq_str)
        assert payload == f"payload-{label}-{seq}", f"garbled line (torn payload): {line!r}"
        seen[label].add(seq)

    assert seen["A"] == set(range(n)), "process A lost or duplicated a line"
    assert seen["B"] == set(range(n)), "process B lost or duplicated a line"


def test_two_concurrent_appenders_produce_only_intact_lines(tmp_path):
    """The row's contract, verbatim: two concurrent appenders produce only
    intact lines — N=200 each, 400 total, none garbled."""
    _run_concurrent_append_fixture(tmp_path, n=200)


# ---------------------------------------------------------------------------
# Failure-class demonstration (relabelled per review F4) — NOT a regression
# guard
# ---------------------------------------------------------------------------
#
# This exercises a hand-rolled `_choreographed_partial_write`, never
# production code — it motivates D2 (why the flock + single-write hardening
# exists at all) by proving the failure class is real, not hypothetical. It
# cannot regress `append_spawn_line`, which has no code path this unsafe; the
# actual production-path regression guard for a torn/short write is
# `test_append_spawn_line_survives_a_short_os_write` below (F1).
#
# A race-based demonstration (two processes writing without synchronisation,
# hoping the scheduler preempts mid-line) would only reproduce the #358
# defect on a scheduler that happens to interleave at the right moment —
# exactly the kind of flake this suite must not carry. Instead this
# CHOREOGRAPHS two unlocked `os.write` calls per process with a `Barrier`,
# which forces ALL of both processes' first-phase writes to land before
# EITHER process's second-phase write (a `Barrier.wait()` cannot return for
# phase 2 until both processes have already completed their phase-1 write and
# called wait() again). That ordering guarantee holds regardless of which
# process's write within a phase lands first, so the corruption below is
# provable, not merely likely: the two original clean lines can never both
# survive intact once their four writes are forced to interleave this way.


def _choreographed_partial_write(barrier, path_str: str, parts: list[str]) -> None:
    import os as _os

    fd = _os.open(path_str, _os.O_WRONLY | _os.O_APPEND | _os.O_CREAT, 0o644)
    try:
        for part in parts:
            barrier.wait()
            _os.write(fd, part.encode("utf-8"))
    finally:
        _os.close(fd)


def test_unlocked_multi_write_append_interleave_failure_class_demonstration(tmp_path):
    """Demonstration, not a regression guard (F4): WITHOUT the lock/single-
    write hardening, two processes' separate `os.write` calls to the same
    `O_APPEND` file CAN — and here, deterministically DO — tear both rows
    apart. This is the failure class `append_spawn_line` exists to close; it
    is never exercised through `append_spawn_line` itself (which has no code
    path this unsafe)."""
    target = tmp_path / "unsafe.tsv"
    target.touch()
    barrier = multiprocessing.Barrier(2)
    line_a = ["AAAA\t", "1111\n"]
    line_b = ["BBBB\t", "2222\n"]
    p1 = multiprocessing.Process(
        target=_choreographed_partial_write, args=(barrier, str(target), line_a)
    )
    p2 = multiprocessing.Process(
        target=_choreographed_partial_write, args=(barrier, str(target), line_b)
    )
    p1.start()
    p2.start()
    p1.join(timeout=10)
    p2.join(timeout=10)
    assert p1.exitcode == 0
    assert p2.exitcode == 0

    raw = target.read_text(encoding="utf-8")
    physical_lines = [ln for ln in raw.split("\n") if ln != ""]
    # The two ORIGINAL rows never both survive intact once the barrier forces
    # every phase-1 write (both processes) to precede every phase-2 write.
    assert set(physical_lines) != {"AAAA\t1111", "BBBB\t2222"}, (
        "the unsafe pattern did not corrupt the two rows — the control no "
        "longer demonstrates the failure class"
    )


# ---------------------------------------------------------------------------
# append_ledger (context.tsv) hardened the same way (CV11)
# ---------------------------------------------------------------------------


def _context_appender_code(skill_dir: Path, scratch: Path, session: Path, label: str, n: int) -> str:
    return (
        "import sys\n"
        f"sys.path.insert(0, {json.dumps(str(skill_dir))})\n"
        "import spawn_ledger\n"
        f"scratch = {json.dumps(str(scratch))}\n"
        f"session = {json.dumps(str(session))}\n"
        f"label = {json.dumps(label)}\n"
        f"n = {n}\n"
        "for i in range(n):\n"
        "    rc = spawn_ledger.main(['--scratch', scratch, '--session', session,\n"
        "                            '--allow-path', '--label', label + '-' + str(i)])\n"
        "    assert rc == spawn_ledger.EXIT_OK, (label, i, rc)\n"
    )


def test_context_tsv_concurrent_appends_stay_intact(tmp_path):
    """`append_ledger` is hardened the same way as `append_spawn_line` (this
    row's premise correction). Two processes each drive 100 launches against
    the same under-threshold fixture (always exactly one 8-field line, no
    hand-off/diet-warn line); every resulting line must still parse as a
    complete 8-field record — none torn or merged with a sibling's."""
    n = 100
    code_a = _context_appender_code(SCRIPT.parent, tmp_path, FIXTURE_UNDER, "A", n)
    code_b = _context_appender_code(SCRIPT.parent, tmp_path, FIXTURE_UNDER, "B", n)
    p1 = subprocess.Popen([sys.executable, "-c", code_a])
    p2 = subprocess.Popen([sys.executable, "-c", code_b])
    r1 = p1.wait(timeout=60)
    r2 = p2.wait(timeout=60)
    assert r1 == 0
    assert r2 == 0

    raw = (tmp_path / "context.tsv").read_text(encoding="utf-8")
    assert raw.endswith("\n")
    physical_lines = raw.split("\n")[:-1]
    assert len(physical_lines) == 2 * n
    for line in physical_lines:
        fields = line.split("\t")
        assert len(fields) == 8, f"garbled context.tsv line: {line!r}"
        assert fields[1] == "launch", f"garbled context.tsv line: {line!r}"
        assert fields[5] == "peak=88512", f"garbled context.tsv line: {line!r}"


# ---------------------------------------------------------------------------
# F1 (fix-forward) — a short os.write must not silently truncate the line
# ---------------------------------------------------------------------------


def test_append_spawn_line_survives_a_short_os_write(tmp_path, monkeypatch):
    """The production-path regression guard for F1: `os.write` is permitted
    to write fewer bytes than requested even for a local regular file.
    Monkeypatch it to a short-write stub (at most 3 bytes per call) and
    assert the FULL line still lands intact — the defect this closes let a
    line like this land as `hello\\tworl` with no error raised."""
    real_write = os.write

    def short_write(fd, data):
        chunk = bytes(data)[:3]
        return real_write(fd, chunk)

    monkeypatch.setattr(spawn_ledger.os, "write", short_write)
    line = "hello\tworld\tpayload-A-1\tkind=build\t-"
    spawn_ledger.append_spawn_line(tmp_path, line)
    assert _spawns_lines(tmp_path) == [line]


def test_context_tsv_append_survives_a_short_os_write(tmp_path, monkeypatch):
    """Same guard for the `context.tsv` path — `append_ledger` shares
    `_atomic_append`/`_write_full` with `append_spawn_line`."""
    real_write = os.write

    def short_write(fd, data):
        chunk = bytes(data)[:5]
        return real_write(fd, chunk)

    monkeypatch.setattr(spawn_ledger.os, "write", short_write)
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session", str(FIXTURE_UNDER),
         "--allow-path", "--label", "CV11-short-write"]
    )
    assert exit_code == 0
    lines = _ledger_lines(tmp_path)
    assert len(lines) == 1
    assert "peak=88512" in lines[0]
    assert "CV11-short-write" in lines[0]


# ---------------------------------------------------------------------------
# F2 (fix-forward) — a write-time OSError must not propagate uncaught
# ---------------------------------------------------------------------------


def test_cli_spawn_line_refuses_on_write_time_oserror(tmp_path, monkeypatch, capsys):
    """F2: an OSError raised DURING the write (ENOSPC etc.) must become
    EXIT_REFUSED with a stderr message, not an unhandled traceback — the same
    contract every other 'cannot take the file' refusal already carries."""

    def failing_write(fd, data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(spawn_ledger.os, "write", failing_write)
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--spawn-line", "a\tb\tc"]
    )
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "No space left on device" in err
    # O_CREAT means the empty file may exist, but no bytes were ever written
    # to it — the failing write is the very first one attempted.
    target = tmp_path / "spawns.tsv"
    assert not target.exists() or target.read_text() == ""


def test_append_ledger_refuses_on_write_time_oserror(tmp_path, monkeypatch):
    """Same guard for `context.tsv`, at the library level: a write-time
    OSError becomes `LedgerRefusal`, matching the documented "refused or
    written, never an uncaught exception" contract (D5)."""

    def failing_write(fd, data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(spawn_ledger.os, "write", failing_write)
    with pytest.raises(spawn_ledger.LedgerRefusal, match="write failed"):
        spawn_ledger.append_ledger(tmp_path, ["a\tb\tc"])


def test_cli_spawn_line_refuses_on_lock_time_oserror(tmp_path, monkeypatch, capsys):
    """Review round 2: `fcntl.flock(LOCK_EX)` used to sit OUTSIDE the
    OSError-to-LedgerRefusal handling, so ENOTSUP/EOPNOTSUPP/ENOLCK on a
    lock-less mount escaped as a raw traceback — contradicting D4's "never
    ... unhandled traceback". Monkeypatch `fcntl.flock` to raise ENOTSUP:
    the library must refuse, the CLI must exit 2 with a stderr message, and
    nothing must be appended."""

    def failing_flock(fd, operation):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(spawn_ledger.fcntl, "flock", failing_flock)
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--spawn-line", "a\tb\tc"]
    )
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "lock failed" in err
    target = tmp_path / "spawns.tsv"
    assert not target.exists() or target.read_text() == ""


# ---------------------------------------------------------------------------
# F3 (fix-forward) — trailing line terminators, and blank lines refused
# ---------------------------------------------------------------------------


def test_one_physical_line_strips_a_trailing_newline_without_forging_a_space():
    """F3: a trailing `\\n`/`\\r\\n` must not become a phantom empty field —
    `"a\\tb\\tc\\n".split("\\n")` has a trailing `""`, and joining it back in
    with a space would corrupt the caller's last TSV column."""
    assert spawn_ledger._one_physical_line("a\tb\tc\n") == "a\tb\tc"
    assert spawn_ledger._one_physical_line("a\tb\tc\r\n") == "a\tb\tc"
    # An embedded terminator, not a trailing one, is still collapsed to a
    # space — this is the pre-existing, still-correct behaviour.
    assert spawn_ledger._one_physical_line("a\tb\nc\td") == "a\tb c\td"


def test_append_spawn_line_with_trailing_newline_writes_the_exact_bytes(tmp_path):
    spawn_ledger.append_spawn_line(tmp_path, "a\tb\tc\n")
    assert (tmp_path / "spawns.tsv").read_bytes() == b"a\tb\tc\n"


def test_append_spawn_line_refuses_an_empty_line(tmp_path):
    with pytest.raises(spawn_ledger.LedgerRefusal, match="blank"):
        spawn_ledger.append_spawn_line(tmp_path, "")
    assert not (tmp_path / "spawns.tsv").exists()


def test_append_spawn_line_refuses_a_whitespace_only_line(tmp_path):
    with pytest.raises(spawn_ledger.LedgerRefusal, match="blank"):
        spawn_ledger.append_spawn_line(tmp_path, "   \n  \n")
    assert not (tmp_path / "spawns.tsv").exists()


def test_cli_spawn_line_refuses_an_empty_line_and_writes_nothing(tmp_path, capsys):
    exit_code = spawn_ledger.main(["--scratch", str(tmp_path), "--spawn-line", ""])
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "blank" in err
    assert not (tmp_path / "spawns.tsv").exists()


def test_cli_spawn_line_refuses_a_whitespace_only_line_and_writes_nothing(tmp_path, capsys):
    exit_code = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--spawn-line", "   "]
    )
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "blank" in err
    assert not (tmp_path / "spawns.tsv").exists()


# --------------------------------------------------------------------------
# Agent-tool spawn reconcile (--reconcile-transcript)
# --------------------------------------------------------------------------

AGENT_FIXTURE = (
    Path(__file__).resolve().parent / "fixtures" / "spawn_ledger"
    / "agent_calls_synthetic.jsonl"
)
HAND_REVIEW_ROW = (
    "2026-09-29T10:00:30Z\tagent review by hand\tclaude-opus-5-5\t"
    "kind=agent-review\t-\n"
)


def _rows(scratch: Path) -> list[list[str]]:
    path = scratch / "spawns.tsv"
    if not path.exists():
        return []
    return [line.split("\t") for line in path.read_text().splitlines() if line]


def test_reconcile_appends_only_the_missing_agent_row(tmp_path):
    (tmp_path / "spawns.tsv").write_text(HAND_REVIEW_ROW)
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--reconcile-transcript", str(AGENT_FIXTURE),
         "--reconcile-only"]
    )
    assert status == 0
    rows = _rows(tmp_path)
    assert len(rows) == 2
    assert rows[0][3] == "kind=agent-review" and rows[0][4] == "-"
    ts, label, model, kind, key, parent = rows[1]
    assert (ts, kind, key, parent) == (
        "2026-09-29T10:20:00Z", "kind=agent-build", "agent=toolu_bld01",
        "parent=unknown",  # the fixture's file stem is not a session UUID
    )
    assert label == "agent:builder build the change"
    assert model == "claude-sonnet-5-5"  # short name mapped: the result names it


def test_reconcile_refuses_symlinked_spawn_ledger(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("unchanged\n", encoding="utf-8")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").symlink_to(victim)

    with pytest.raises(spawn_ledger.LedgerRefusal, match="spawn ledger.*symlink|symlink.*spawn ledger"):
        spawn_ledger.reconcile_spawns(scratch, AGENT_FIXTURE)
    assert victim.read_text(encoding="utf-8") == "unchanged\n"


def test_reconcile_rerun_appends_nothing(tmp_path):
    (tmp_path / "spawns.tsv").write_text(HAND_REVIEW_ROW)
    argv = ["--scratch", str(tmp_path), "--reconcile-transcript", str(AGENT_FIXTURE),
            "--reconcile-only"]
    spawn_ledger.main(argv)
    before = (tmp_path / "spawns.tsv").read_text()
    assert spawn_ledger.main(argv) == 0
    assert (tmp_path / "spawns.tsv").read_text() == before


def test_reconcile_repeated_message_counts_once_without_any_hand_row(tmp_path):
    spawn_ledger.main(
        ["--scratch", str(tmp_path), "--reconcile-transcript", str(AGENT_FIXTURE),
         "--reconcile-only"]
    )
    rows = _rows(tmp_path)
    # msg_A appears on 3 lines and the sidechain call is not the seat's own.
    assert [r[3] for r in rows] == [
        "kind=agent-review(reviewer)", "kind=agent-build"
    ]
    assert [r[4] for r in rows] == ["agent=toolu_rev01", "agent=toolu_bld01"]
    assert rows[0][2] == "opus"  # no result names a served id: verbatim


def test_reconcile_hand_row_outside_time_window_is_not_a_match(tmp_path):
    (tmp_path / "spawns.tsv").write_text(
        "2026-09-29T14:00:00Z\told review\tclaude-opus-5-5\tkind=agent-review\t-\n"
    )
    spawn_ledger.main(
        ["--scratch", str(tmp_path), "--reconcile-transcript", str(AGENT_FIXTURE),
         "--reconcile-only"]
    )
    assert len(_rows(tmp_path)) == 3


def test_budget_check_over_a_transcript_without_agent_calls_leaves_spawns_untouched(
    tmp_path, monkeypatch
):
    transcript = tmp_path / "plain.jsonl"
    transcript.write_text(
        json.dumps({"type": "assistant", "timestamp": "2026-09-29T10:00:00Z",
                    "message": {"id": "m1", "role": "assistant",
                                "content": [{"type": "text", "text": "hi"}],
                                "usage": {"input_tokens": 1}}}) + "\n"
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text(HAND_REVIEW_ROW)
    _install_claude_seat(tmp_path, monkeypatch, transcript)
    assert spawn_ledger.main(_claude_context_args(scratch)) == 0
    assert (scratch / "spawns.tsv").read_text() == HAND_REVIEW_ROW


def test_budget_check_refuses_an_explicit_transcript_that_is_not_the_seats_own(
    tmp_path, monkeypatch, capsys
):
    other = tmp_path / "other.jsonl"
    other.write_text(AGENT_FIXTURE.read_text())
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    _install_claude_seat(tmp_path, monkeypatch, AGENT_FIXTURE, PARENT_ID)
    status = spawn_ledger.main(
        _claude_context_args(scratch, PARENT_ID)
        + ["--reconcile-transcript", str(other)]
    )
    assert status == spawn_ledger.EXIT_REFUSED
    assert "not this seat's own transcript" in capsys.readouterr().err
    assert not (scratch / "spawns.tsv").exists()


def test_budget_check_accepts_an_explicit_path_equal_to_the_seats_own(
    tmp_path, monkeypatch
):
    installed = _install_claude_seat(
        tmp_path, monkeypatch, AGENT_FIXTURE, PARENT_ID
    )
    assert spawn_ledger.main(
        _claude_context_args(tmp_path, PARENT_ID)
        + ["--reconcile-transcript", str(installed)]
    ) == 0
    assert len(_rows(tmp_path)) == 2


def _hand_row_scratch(tmp_path, row):
    (tmp_path / "spawns.tsv").write_text(row)
    spawn_ledger.main(
        ["--scratch", str(tmp_path), "--reconcile-transcript", str(AGENT_FIXTURE),
         "--reconcile-only"]
    )
    return _rows(tmp_path)


@pytest.mark.parametrize("stamp", ["", "-", "not-a-time"])
def test_reconcile_hand_row_without_a_usable_timestamp_never_matches(tmp_path, stamp):
    rows = _hand_row_scratch(
        tmp_path, f"{stamp}\tby hand\tclaude-opus-5-5\tkind=agent-review\t-\n"
    )
    assert len(rows) == 3


@pytest.mark.parametrize("model", ["", "-", "unspecified"])
def test_reconcile_hand_row_with_empty_or_placeholder_model_never_matches(
    tmp_path, model
):
    rows = _hand_row_scratch(
        tmp_path,
        f"2026-09-29T10:00:30Z\tby hand\t{model}\tkind=agent-review\t-\n",
    )
    assert len(rows) == 3


def test_models_compatible_is_token_based_not_substring():
    ok = spawn_ledger._models_compatible
    assert ok("claude-sonnet-5-5", "claude-sonnet-5-5")
    assert ok("sonnet", "claude-sonnet-5-5")
    assert ok("claude-opus-5-5", "opus")
    assert not ok("opus", "claude-sonnet-5-5")
    assert not ok("son", "claude-sonnet-5-5")
    assert not ok("5", "claude-sonnet-5-5")
    assert not ok("claude-sonnet-5-5", "claude-sonnet-5-4")
    assert not ok("-", "claude-sonnet-5-5")
    assert not ok("", "sonnet")


def test_agent_kinds_are_only_build_or_review_with_the_type_recorded(tmp_path):
    kind = spawn_ledger._agent_kind
    assert kind("builder") == "agent-build"
    assert kind("reviewer") == "agent-review(reviewer)"
    assert kind("general-purpose") == "agent-review(general-purpose)"
    assert kind(None) == "agent-review(-)"
    lines = [
        {"type": "assistant", "timestamp": "2026-09-29T10:00:00Z",
         "message": {"id": "m1", "role": "assistant", "content": [
             {"type": "tool_use", "id": "toolu_gp", "name": "Agent",
              "input": {"subagent_type": "general-purpose", "description": "look",
                        "model": "haiku"}}]}},
    ]
    transcript = tmp_path / "gp.jsonl"
    transcript.write_text("".join(json.dumps(x) + "\n" for x in lines))
    scratch = tmp_path / "s"
    scratch.mkdir()
    spawn_ledger.main(["--scratch", str(scratch), "--reconcile-transcript",
                       str(transcript), "--reconcile-only"])
    assert _rows(scratch)[0][3] == "kind=agent-review(general-purpose)"
    assert "agent-other" not in (scratch / "spawns.tsv").read_text()


def test_reconcile_reports_skipped_malformed_lines(tmp_path, capsys):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("{not json\n" + AGENT_FIXTURE.read_text() + "also bad\n")
    scratch = tmp_path / "s"
    scratch.mkdir()
    status = spawn_ledger.main(["--scratch", str(scratch), "--reconcile-transcript",
                                str(transcript), "--reconcile-only"])
    assert status == 0
    assert "skipped_lines=2" in capsys.readouterr().err


@pytest.mark.parametrize(
    "bad",
    [
        '{"type": "assistant", "message": {"content": [{"type": "tool_use", "name":"Agent", "id": "toolu_x"',
        '{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Agent"',
        '{"type": "tool_use", "x": "Agent" ',
    ],
)
def test_reconcile_refuses_a_malformed_line_that_holds_an_agent_call(
    tmp_path, capsys, bad
):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(AGENT_FIXTURE.read_text() + bad + "\n")
    scratch = tmp_path / "s"
    scratch.mkdir()
    status = spawn_ledger.main(["--scratch", str(scratch), "--reconcile-transcript",
                                str(transcript), "--reconcile-only"])
    assert status == spawn_ledger.EXIT_REFUSED
    assert "malformed transcript line" in capsys.readouterr().err
    assert not (scratch / "spawns.tsv").exists()


def test_reconcile_missing_transcript_is_exit_missing(tmp_path):
    assert spawn_ledger.main(
        ["--scratch", str(tmp_path), "--reconcile-transcript",
         str(tmp_path / "nope.jsonl"), "--reconcile-only"]
    ) == spawn_ledger.EXIT_MISSING
    assert not (tmp_path / "spawns.tsv").exists()


@pytest.mark.parametrize("bad_id", ['"id": "", ', '"id": 7, ', ""])
def test_reconcile_refuses_an_agent_call_without_a_usable_id(tmp_path, capsys, bad_id):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        '{"type": "assistant", "message": {"id": "m1", "content": '
        '[{"type": "tool_use", "name": "Agent", ' + bad_id +
        '"input": {"subagent_type": "builder", "model": "sonnet"}}]}}\n'
    )
    scratch = tmp_path / "s"
    scratch.mkdir()
    status = spawn_ledger.main(["--scratch", str(scratch), "--reconcile-transcript",
                                str(transcript), "--reconcile-only"])
    assert status == spawn_ledger.EXIT_REFUSED
    assert "missing or empty id" in capsys.readouterr().err
    assert not (scratch / "spawns.tsv").exists()


def test_served_model_id_does_not_capture_trailing_punctuation():
    found = spawn_ledger._SERVED_MODEL_RE.findall(
        "MODEL: claude-sonnet-5-5. and claude-opus-5-5, or claude-haiku-4-5-"
    )
    assert found == ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-4-5"]


# ---------------------------------------------------------------------------
# parent= / child= attribution fields
# ---------------------------------------------------------------------------

PARENT_ID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
OTHER_ID = "11111111-2222-4333-8444-555555555555"


def test_spawn_line_appends_parent_from_explicit_flag(tmp_path, capsys):
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", PARENT_ID,
         "--spawn-line", "ts\tlab\tmodel\tkind=x\t-"]
    )
    capsys.readouterr()
    assert status == 0
    assert _spawns_lines(tmp_path) == [f"ts\tlab\tmodel\tkind=x\t-\tparent={PARENT_ID}"]


def test_spawn_line_parent_falls_back_through_env_then_session_id(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", PARENT_ID)
    spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session-id", OTHER_ID,
         "--spawn-line", "ts\ta\tm\tkind=x\t-"]
    )
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session-id", OTHER_ID,
         "--spawn-line", "ts\tb\tm\tkind=x\t-"]
    )
    capsys.readouterr()
    assert [line.rsplit("\t", 1)[1] for line in _spawns_lines(tmp_path)] == [
        f"parent={PARENT_ID}", f"parent={OTHER_ID}",
    ]


def test_spawn_line_malformed_explicit_parent_is_refused(tmp_path, capsys):
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", "not-a-uuid",
         "--spawn-line", "ts\ta\tm\tkind=x\t-"]
    )
    assert status != 0
    assert "not a session id" in capsys.readouterr().err
    assert _spawns_lines(tmp_path) == []


def test_spawn_line_empty_explicit_parent_is_refused(tmp_path, capsys):
    """An explicitly empty value is invalid, not permission to use a fallback."""
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", "",
         "--spawn-line", "ts\ta\tm\tkind=x\t-"]
    )
    assert status == spawn_ledger.EXIT_REFUSED
    assert "not a session id" in capsys.readouterr().err
    assert _spawns_lines(tmp_path) == []


def test_spawn_line_skips_a_malformed_env_parent_for_the_next_valid_source(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CLAUDE_SESSION_ID", "not-a-uuid")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", PARENT_ID)
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--spawn-line", "ts\ta\tm\tkind=x\t-"]
    )
    capsys.readouterr()
    assert status == 0
    assert _spawns_lines(tmp_path) == [f"ts\ta\tm\tkind=x\t-\tparent={PARENT_ID}"]


def test_spawn_line_all_malformed_candidates_record_unknown(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CLAUDE_SESSION_ID", "not-a-uuid")
    spawn_ledger.main(
        ["--scratch", str(tmp_path), "--session-id", "also-bad",
         "--spawn-line", "ts\ta\tm\tkind=x\t-"]
    )
    capsys.readouterr()
    assert _spawns_lines(tmp_path) == ["ts\ta\tm\tkind=x\t-\tparent=unknown"]


def test_spawn_line_replaces_embedded_unknown_parent_when_parent_resolves(
    tmp_path, capsys
):
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", PARENT_ID,
         "--spawn-line", "ts\ta\tm\tkind=x\t-\tparent=unknown"]
    )
    capsys.readouterr()
    assert status == 0
    assert _spawns_lines(tmp_path) == [
        f"ts\ta\tm\tkind=x\t-\tparent={PARENT_ID}"
    ]


def test_spawn_line_refuses_parent_that_is_not_the_trailing_suffix(tmp_path, capsys):
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", PARENT_ID,
         "--spawn-line", f"ts\ta\tm\tkind=x\t-\tparent={PARENT_ID}\texit=0"]
    )
    assert status != 0
    assert "outside the trailing" in capsys.readouterr().err
    assert _spawns_lines(tmp_path) == []


def test_spawn_line_refuses_a_child_that_is_not_after_parent(tmp_path, capsys):
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", PARENT_ID,
         "--spawn-line", "ts\ta\tm\tkind=x\t-\tchild=abc"]
    )
    assert status != 0
    assert _spawns_lines(tmp_path) == []


def test_spawn_line_drops_a_stray_earlier_child_field(tmp_path, capsys):
    line = (
        f"ts\ta\tm\tkind=x\t-\tchild=stale\texit=0\tparent={PARENT_ID}"
        "\tchild=current"
    )
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", PARENT_ID,
         "--spawn-line", line]
    )
    capsys.readouterr()
    assert status == 0
    assert _spawns_lines(tmp_path) == [
        f"ts\ta\tm\tkind=x\t-\texit=0\tparent={PARENT_ID}\tchild=current"
    ]


@pytest.mark.parametrize("suffix", ["\tparent={p}", "\tparent={p}\tchild=abc123"])
def test_spawn_line_keeps_each_accepted_suffix_shape(tmp_path, capsys, suffix):
    line = "ts\ta\tm\tkind=x\t-\texit=0" + suffix.format(p=PARENT_ID)
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", PARENT_ID,
         "--spawn-line", line]
    )
    capsys.readouterr()
    assert status == 0
    assert _spawns_lines(tmp_path) == [line]


def test_spawn_line_refuses_an_embedded_parent_that_differs_from_the_resolved_one(
    tmp_path, capsys
):
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", OTHER_ID,
         "--spawn-line", f"ts\ta\tm\tkind=x\t-\tparent={PARENT_ID}"]
    )
    assert status != 0
    assert "differs from the resolved parent" in capsys.readouterr().err
    assert _spawns_lines(tmp_path) == []


def test_spawn_line_refuses_a_mismatch_against_the_env_resolved_parent(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", OTHER_ID)
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path),
         "--spawn-line", f"ts\ta\tm\tkind=x\t-\tparent={PARENT_ID}"]
    )
    capsys.readouterr()
    assert status != 0
    assert _spawns_lines(tmp_path) == []


def test_spawn_line_refuses_more_than_one_parent_field(tmp_path, capsys):
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", PARENT_ID,
         "--spawn-line",
         f"ts\ta\tm\tkind=x\t-\tparent={PARENT_ID}\tparent={PARENT_ID}"]
    )
    assert status != 0
    assert "more than one parent=" in capsys.readouterr().err
    assert _spawns_lines(tmp_path) == []


@pytest.mark.parametrize("bad", ["", "garbage", "0a1b2c3d-4e5f"])
def test_spawn_line_refuses_a_parent_value_that_is_not_a_uuid_or_unknown(
    tmp_path, capsys, bad
):
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", PARENT_ID,
         "--spawn-line", f"ts\ta\tm\tkind=x\t-\tparent={bad}"]
    )
    assert status != 0
    assert "neither a session id nor unknown" in capsys.readouterr().err
    assert _spawns_lines(tmp_path) == []


def test_spawn_line_keeps_an_embedded_parent_equal_to_the_resolved_one(
    tmp_path, capsys
):
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path), "--parent-session", PARENT_ID,
         "--spawn-line", f"ts\ta\tm\tkind=x\t-\tparent={PARENT_ID.upper()}"]
    )
    capsys.readouterr()
    assert status == 0
    assert _spawns_lines(tmp_path) == [
        f"ts\ta\tm\tkind=x\t-\tparent={PARENT_ID.upper()}"
    ]


def test_spawn_line_keeps_an_embedded_parent_when_nothing_resolves(tmp_path, capsys):
    status = spawn_ledger.main(
        ["--scratch", str(tmp_path),
         "--spawn-line", f"ts\ta\tm\tkind=x\t-\tparent={PARENT_ID}"]
    )
    capsys.readouterr()
    assert status == 0
    assert _spawns_lines(tmp_path) == [f"ts\ta\tm\tkind=x\t-\tparent={PARENT_ID}"]


def _seat_transcript(tmp_path: Path) -> Path:
    session = tmp_path / "projects" / f"{PARENT_ID}.jsonl"
    session.parent.mkdir(parents=True)
    session.write_bytes(AGENT_FIXTURE.read_bytes())
    return session


def test_reconcile_row_carries_parent_and_no_child_without_a_child_transcript(tmp_path):
    session = _seat_transcript(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    assert spawn_ledger.main(
        ["--scratch", str(scratch), "--reconcile-transcript", str(session),
         "--reconcile-only"]
    ) == 0
    rows = _rows(scratch)
    assert rows and all(row[5] == f"parent={PARENT_ID}" for row in rows)
    assert all(len(row) == 6 for row in rows)


def _subagent(
    session: Path,
    agent_id: str,
    tool_use_id: str,
    first_line: dict | None,
    *later_lines: dict,
):
    """A synthetic sub-agent transcript plus its meta (no real transcript copied)."""
    subagents = session.with_suffix("") / "subagents"
    subagents.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(first_line) if first_line is not None else "not json"]
    lines.extend(json.dumps(line) for line in later_lines)
    (subagents / f"agent-{agent_id}.jsonl").write_text("\n".join(lines) + "\n")
    (subagents / f"agent-{agent_id}.meta.json").write_text(
        json.dumps({"toolUseId": tool_use_id})
    )


def _single_agent_session(tmp_path: Path, model: str = "sonnet") -> Path:
    session = tmp_path / "projects" / f"{PARENT_ID}.jsonl"
    session.parent.mkdir(parents=True)
    events = [
        {
            "type": "assistant",
            "timestamp": "2026-09-29T10:00:00Z",
            "message": {
                "id": "m1",
                "content": [{
                    "type": "tool_use",
                    "id": "toolu_one",
                    "name": "Agent",
                    "input": {
                        "subagent_type": "general-purpose",
                        "description": "inspect",
                        "model": model,
                    },
                }],
            },
        },
        {
            "type": "user",
            "message": {
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": "toolu_one",
                    "content": "done",
                }],
            },
        },
    ]
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    return session


def test_reconcile_prefers_served_model_from_the_subagent_transcript(tmp_path):
    session = _single_agent_session(tmp_path)
    _subagent(
        session,
        "a00b5e9d66f7be800",
        "toolu_one",
        {
            "sessionId": PARENT_ID,
            "agentId": "a00b5e9d66f7be800",
            "message": {"model": "claude-sonnet-5-5"},
        },
    )

    row = _reconcile_child_rows(tmp_path, session)["agent=toolu_one"]

    assert row[2] == "claude-sonnet-5-5"
    assert row[3] == "kind=agent-review(general-purpose)"


def test_reconcile_reads_served_model_from_a_later_assistant_event(tmp_path):
    session = _single_agent_session(tmp_path)
    _subagent(
        session,
        "a00b5e9d66f7be800",
        "toolu_one",
        {
            "type": "user",
            "sessionId": PARENT_ID,
            "agentId": "a00b5e9d66f7be800",
            "message": {"content": "inspect"},
        },
        {
            "type": "assistant",
            "message": {"model": "claude-sonnet-5-5", "content": []},
        },
    )

    row = _reconcile_child_rows(tmp_path, session)["agent=toolu_one"]

    assert row[2] == "claude-sonnet-5-5"


def test_reconcile_later_model_scan_continues_across_a_blank_line(tmp_path):
    session = _single_agent_session(tmp_path)
    agent_id = "a00b5e9d66f7be800"
    _subagent(
        session,
        agent_id,
        "toolu_one",
        {
            "type": "user",
            "sessionId": PARENT_ID,
            "agentId": agent_id,
            "message": {"content": "inspect"},
        },
    )
    child = session.with_suffix("") / "subagents" / f"agent-{agent_id}.jsonl"
    with child.open("a", encoding="utf-8") as handle:
        handle.write(
            "\n"
            + json.dumps({
                "type": "assistant",
                "message": {"model": "claude-sonnet-5-5", "content": []},
            })
            + "\n"
        )

    row = _reconcile_child_rows(tmp_path, session)["agent=toolu_one"]

    assert row[2] == "claude-sonnet-5-5"


def test_reconcile_prefers_transcript_model_over_a_different_call_alias(tmp_path):
    session = _single_agent_session(tmp_path, model="opus")
    _subagent(
        session,
        "a00b5e9d66f7be800",
        "toolu_one",
        {
            "type": "user",
            "sessionId": PARENT_ID,
            "agentId": "a00b5e9d66f7be800",
            "message": {"content": "inspect"},
        },
        {
            "type": "assistant",
            "message": {"model": "claude-sonnet-5-5", "content": []},
        },
    )

    row = _reconcile_child_rows(tmp_path, session)["agent=toolu_one"]

    assert row[2] == "claude-sonnet-5-5"


def test_reconcile_keeps_child_when_a_later_transcript_line_is_undecodable(tmp_path):
    session = _single_agent_session(tmp_path)
    agent_id = "a00b5e9d66f7be800"
    _subagent(
        session,
        agent_id,
        "toolu_one",
        {
            "type": "user",
            "sessionId": PARENT_ID,
            "agentId": agent_id,
            "message": {"content": "inspect"},
        },
    )
    transcript = session.with_suffix("") / "subagents" / f"agent-{agent_id}.jsonl"
    with transcript.open("ab") as handle:
        handle.write(b"\xff\xfe\n")

    row = _reconcile_child_rows(tmp_path, session)["agent=toolu_one"]

    assert row[5:] == [
        f"parent={PARENT_ID}", f"child={agent_id}", "model_source=call"
    ]


def test_reconcile_finished_child_without_model_uses_call_model_with_source(
    tmp_path,
):
    session = _single_agent_session(tmp_path)
    agent_id = "a00b5e9d66f7be800"
    _subagent(
        session,
        agent_id,
        "toolu_one",
        {"sessionId": PARENT_ID, "agentId": agent_id},
    )

    row = _reconcile_child_rows(tmp_path, session)["agent=toolu_one"]

    assert row[2] == "sonnet"
    assert row[-1] == "model_source=call"


def test_reconcile_fallback_resolves_alias_through_the_call_model_path(tmp_path):
    session = _single_agent_session(tmp_path)
    session.write_text(
        session.read_text(encoding="utf-8").replace(
            '"content": "done"', '"content": "ran on claude-sonnet-5-5 ok"'
        ),
        encoding="utf-8",
    )
    agent_id = "a00b5e9d66f7be800"
    _subagent(
        session,
        agent_id,
        "toolu_one",
        {"sessionId": PARENT_ID, "agentId": agent_id},
    )

    row = _reconcile_child_rows(tmp_path, session)["agent=toolu_one"]

    assert row[2] == "claude-sonnet-5-5"
    assert row[-1] == "model_source=call"


def test_reconcile_general_purpose_spawn_resolves_served_id_skipping_bad_lines(tmp_path):
    """General-purpose spawns may interleave unparseable lines before
    the assistant record that carries the served model in its child transcript.
    Must continue the scan (as resolve_spawn_model does) rather than break, else
    falls back to call alias when result lacks the id string.
    """
    session = _single_agent_session(tmp_path)
    agent_id = "a00b5e9d66f7be800"
    _subagent(
        session,
        agent_id,
        "toolu_one",
        {
            "type": "user",
            "sessionId": PARENT_ID,
            "agentId": agent_id,
            "message": {"content": "inspect"},
        },
    )
    transcript = session.with_suffix("") / "subagents" / f"agent-{agent_id}.jsonl"
    with transcript.open("ab") as handle:
        handle.write(b"\xff\xfe\xfa\n")  # undecodable bytes (UnicodeDecodeError path)
        handle.write(b"not json\n")  # unparseable json (ValueError path)
        handle.write(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"model": "claude-sonnet-5-5", "content": []},
                }
            ).encode("utf-8")
            + b"\n"
        )

    row = _reconcile_child_rows(tmp_path, session)["agent=toolu_one"]

    assert row[2] == "claude-sonnet-5-5"
    assert "model_source=call" not in row


def test_reconcile_background_spawn_waits_for_served_model_after_launch_ack(
    tmp_path, monkeypatch,
):
    session = _single_agent_session(tmp_path)
    _fixed_now(monkeypatch, "2026-09-29T10:00:00Z")  # young: before the expiry
    events = [json.loads(line) for line in session.read_text().splitlines()]
    events[0]["message"]["content"][0]["input"]["run_in_background"] = True
    events[1]["message"]["content"][0]["content"] = (
        "Async agent launched successfully (agent id pending)"
    )
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    agent_id = "a00b5e9d66f7be800"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    argv = [
        "--scratch", str(scratch), "--reconcile-transcript", str(session),
        "--reconcile-only",
    ]

    assert spawn_ledger.main(argv) == 0
    assert _rows(scratch) == []

    _subagent(
        session,
        agent_id,
        "toolu_one",
        {
            "type": "user",
            "sessionId": PARENT_ID,
            "agentId": agent_id,
            "message": {"content": "inspect"},
        },
    )
    assert spawn_ledger.main(argv) == 0
    assert _rows(scratch) == []

    child = session.with_suffix("") / "subagents" / f"agent-{agent_id}.jsonl"
    with child.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "type": "assistant",
            "message": {"model": "claude-sonnet-5-5", "content": []},
        }) + "\n")

    assert spawn_ledger.main(argv) == 0
    rows = _rows(scratch)
    assert len(rows) == 1
    assert rows[0][2] == "claude-sonnet-5-5"
    assert rows[0][3:7] == [
        "kind=agent-review(general-purpose)", "agent=toolu_one",
        f"parent={PARENT_ID}", f"child={agent_id}",
    ]
    assert "model_source=call" not in rows[0]
    assert spawn_ledger.main(argv) == 0
    assert _rows(scratch) == rows


def test_reconcile_defers_child_until_its_served_model_appears(tmp_path):
    session = _single_agent_session(tmp_path)
    parent_events = session.read_text(encoding="utf-8").splitlines()
    session.write_text(parent_events[0] + "\n", encoding="utf-8")
    agent_id = "a00b5e9d66f7be800"
    _subagent(
        session,
        agent_id,
        "toolu_one",
        {
            "type": "user",
            "sessionId": PARENT_ID,
            "agentId": agent_id,
            "message": {"content": "inspect"},
        },
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    argv = [
        "--scratch", str(scratch), "--reconcile-transcript", str(session),
        "--reconcile-only",
    ]

    assert spawn_ledger.main(argv) == 0
    assert _rows(scratch) == []

    child = session.with_suffix("") / "subagents" / f"agent-{agent_id}.jsonl"
    with child.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "type": "assistant",
            "message": {"model": "claude-sonnet-5-5", "content": []},
        }) + "\n")

    assert spawn_ledger.main(argv) == 0
    row = _rows(scratch)[0]
    assert row[2] == "claude-sonnet-5-5"
    assert "model_source=call" not in row


def _background_agent_session(tmp_path: Path, timestamp: str, model: str = "sonnet") -> Path:
    """A one-call parent transcript: a background Agent launch never
    acknowledged — no tool_result records a completion, so the call stays
    deferred until the expiry writes its row."""
    session = tmp_path / "projects" / f"{PARENT_ID}.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(json.dumps({
        "type": "assistant",
        "timestamp": timestamp,
        "message": {
            "id": "m1",
            "content": [{
                "type": "tool_use",
                "id": "toolu_bg",
                "name": "Agent",
                "input": {
                    "subagent_type": "general-purpose",
                    "description": "inspect",
                    "model": model,
                    "run_in_background": True,
                },
            }],
        },
    }) + "\n")
    return session


def _fixed_now(monkeypatch, iso: str):
    when = spawn_ledger._parse_iso(iso)
    monkeypatch.setattr(spawn_ledger, "_now", lambda: when)


def test_reconcile_background_call_without_a_child_is_deferred_while_young(
    tmp_path, monkeypatch,
):
    session = _background_agent_session(tmp_path, "2026-09-29T10:00:00Z")
    _fixed_now(monkeypatch, "2026-09-29T15:59:59Z")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    assert spawn_ledger.main([
        "--scratch", str(scratch), "--reconcile-transcript", str(session),
        "--reconcile-only",
    ]) == 0
    assert _rows(scratch) == []


@pytest.mark.parametrize("timestamp", [None, "not-a-timestamp"])
def test_reconcile_background_call_with_unknown_age_stays_deferred(
    tmp_path, monkeypatch, timestamp,
):
    session = _background_agent_session(tmp_path, timestamp)
    _fixed_now(monkeypatch, "2026-09-30T16:00:00Z")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    assert spawn_ledger.reconcile_spawns(scratch, session)[0] == 0
    assert _rows(scratch) == [], "a call without a known age must stay deferred"


def test_reconcile_old_background_call_without_a_child_writes_the_alias_row(
    tmp_path, monkeypatch,
):
    session = _background_agent_session(tmp_path, "2026-09-29T10:00:00Z")
    _fixed_now(monkeypatch, "2026-09-29T16:00:00Z")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    argv = [
        "--scratch", str(scratch), "--reconcile-transcript", str(session),
        "--reconcile-only",
    ]

    assert spawn_ledger.main(argv) == 0
    rows = _rows(scratch)
    assert len(rows) == 1
    assert rows[0][:3] == [
        "2026-09-29T10:00:00Z", "agent:general-purpose inspect", "sonnet",
    ]
    assert rows[0][3:] == [
        "kind=agent-review(general-purpose)", "agent=toolu_bg",
        f"parent={PARENT_ID}", "model_source=call", "note=deferred-expired",
    ]
    # A rerun over the settle-when-young ledger appends nothing: the row is
    # keyed by its `agent=` field.
    assert spawn_ledger.main(argv) == 0
    assert len(_rows(scratch)) == 1


def test_reconcile_deferred_expired_row_is_upgraded_in_place_once_the_child_names_its_model(
    tmp_path, monkeypatch,
):
    session = _background_agent_session(tmp_path, "2026-09-29T10:00:00Z")
    _fixed_now(monkeypatch, "2026-09-29T16:00:00Z")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    argv = [
        "--scratch", str(scratch), "--reconcile-transcript", str(session),
        "--reconcile-only",
    ]
    assert spawn_ledger.main(argv) == 0
    before = (scratch / "spawns.tsv").read_text().splitlines()
    assert len(before) == 1 and "note=deferred-expired" in before[0]

    agent_id = "a00b5e9d66f7be800"
    _subagent(
        session,
        agent_id,
        "toolu_bg",
        {
            "type": "user",
            "sessionId": PARENT_ID,
            "agentId": agent_id,
            "message": {"content": "inspect"},
        },
        {
            "type": "assistant",
            "message": {"model": "claude-sonnet-5-5", "content": []},
        },
    )
    assert spawn_ledger.main(argv) == 0
    rows = (scratch / "spawns.tsv").read_text().splitlines()
    assert len(rows) == 1
    fields = rows[0].split("\t")
    assert fields[2] == "claude-sonnet-5-5"
    assert fields[5:] == [
        f"parent={PARENT_ID}", f"child={agent_id}",
    ]
    assert "model_source=call" not in fields
    assert "note=deferred-expired" not in fields
    expected = before[0].split("\t")
    expected[2] = "claude-sonnet-5-5"
    expected[expected.index("model_source=call")] = f"child={agent_id}"
    expected.remove("note=deferred-expired")
    assert (scratch / "spawns.tsv").read_bytes() == ("\t".join(expected) + "\n").encode()
    # The upgrade is idempotent: a rerun rewrites nothing.
    assert spawn_ledger.main(argv) == 0
    assert (scratch / "spawns.tsv").read_text().splitlines() == rows


def test_reconcile_upgrade_enospc_preserves_previous_ledger(tmp_path, monkeypatch):
    session = _background_agent_session(tmp_path, "2026-09-29T10:00:00Z")
    _fixed_now(monkeypatch, "2026-09-29T16:00:00Z")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    spawn_ledger.reconcile_spawns(scratch, session)
    path = scratch / "spawns.tsv"
    before = path.read_bytes()
    agent_id = "a00b5e9d66f7be800"
    _subagent(session, agent_id, "toolu_bg", {
        "type": "user", "sessionId": PARENT_ID, "agentId": agent_id,
        "message": {"content": "inspect"},
    }, {
        "type": "assistant",
        "message": {"model": "claude-sonnet-5-5", "content": []},
    })
    original_write = spawn_ledger.os.write
    writes = 0

    def short_then_enospc(fd, payload):
        nonlocal writes
        writes += 1
        if writes == 1:
            return original_write(fd, payload[:3])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(spawn_ledger.os, "write", short_then_enospc)
    with pytest.raises(spawn_ledger.LedgerRefusal, match="rewrite failed"):
        spawn_ledger.reconcile_spawns(scratch, session)
    assert writes == 2, "the rewrite must retry after a short write"
    assert path.read_bytes() == before, "a failed rewrite must preserve the old ledger bytes"


def test_reconcile_upgrade_preserves_a_concurrent_append(tmp_path, monkeypatch):
    session = _background_agent_session(tmp_path, "2026-09-29T10:00:00Z")
    _fixed_now(monkeypatch, "2026-09-29T16:00:00Z")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    assert spawn_ledger.reconcile_spawns(scratch, session)[0] == 1
    agent_id = "a00b5e9d66f7be800"
    _subagent(session, agent_id, "toolu_bg", {
        "type": "user", "sessionId": PARENT_ID, "agentId": agent_id,
        "message": {"content": "inspect"},
    }, {
        "type": "assistant", "message": {"model": "claude-sonnet-5-5", "content": []},
    })
    started = threading.Event()
    opened = threading.Event()
    finished = threading.Event()
    concurrent = (
        "2026-09-29T10:01:00Z\tbuild: concurrent\tsonnet\t"
        f"kind=agent-build\tagent=concurrent\tparent={PARENT_ID}"
    )

    def append():
        started.set()
        spawn_ledger.append_spawn_line(scratch, concurrent)
        finished.set()

    original_open = spawn_ledger.os.open

    def tracked_open(path, flags, *args, **kwargs):
        fd = original_open(path, flags, *args, **kwargs)
        if threading.current_thread() is not threading.main_thread() and str(path).endswith("spawns.tsv"):
            opened.set()
        return fd

    monkeypatch.setattr(spawn_ledger.os, "open", tracked_open)

    original = spawn_ledger._upgrade_deferred_expired_rows
    threads = []

    def interleave(rows, children):
        thread = threading.Thread(target=append)
        threads.append(thread)
        thread.start()
        assert started.wait(2)
        assert opened.wait(2), "the appender must hold an old inode descriptor"
        finished.wait(0.2)
        return original(rows, children)

    monkeypatch.setattr(spawn_ledger, "_upgrade_deferred_expired_rows", interleave)
    assert spawn_ledger.reconcile_spawns(scratch, session)[0] == 0
    for thread in threads:
        thread.join(timeout=2)
    assert finished.is_set()
    rows = _rows(scratch)
    assert len(rows) == 2, "a concurrent append must survive the upgrade rewrite"
    assert any("agent=concurrent" in row for row in rows)


def test_reconcile_builder_call_records_agent_build_kind(tmp_path):
    transcript = tmp_path / "builder.jsonl"
    transcript.write_text(json.dumps({
        "type": "assistant",
        "timestamp": "2026-09-29T10:00:00Z",
        "message": {
            "id": "m1",
            "content": [{
                "type": "tool_use",
                "id": "toolu_builder",
                "name": "Agent",
                "input": {"subagent_type": "builder", "model": "sonnet"},
            }],
        },
    }) + "\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    assert spawn_ledger.main([
        "--scratch", str(scratch), "--reconcile-transcript", str(transcript),
        "--reconcile-only",
    ]) == 0
    assert _rows(scratch)[0][3] == "kind=agent-build"


def _reconcile_child_rows(tmp_path: Path, session: Path) -> dict[str, list[str]]:
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    spawn_ledger.main(
        ["--scratch", str(scratch), "--reconcile-transcript", str(session),
         "--reconcile-only"]
    )
    return {row[4]: row for row in _rows(scratch)}


def test_reconcile_row_carries_child_only_for_the_call_with_a_child_transcript(tmp_path):
    session = _seat_transcript(tmp_path)
    _subagent(
        session, "a00b5e9d66f7be800", "toolu_bld01",
        {"sessionId": PARENT_ID, "agentId": "a00b5e9d66f7be800"},
    )
    # A meta whose transcript is missing must not produce a child field.
    (session.with_suffix("") / "subagents" / "agent-gone.meta.json").write_text(
        json.dumps({"toolUseId": "toolu_rev01"})
    )
    by_key = _reconcile_child_rows(tmp_path, session)
    assert by_key["agent=toolu_bld01"][5:] == [
        f"parent={PARENT_ID}", "child=a00b5e9d66f7be800", "model_source=call"
    ]
    assert by_key["agent=toolu_rev01"][5:] == [f"parent={PARENT_ID}"]


def test_reconcile_omits_child_when_the_transcript_agent_id_disagrees_with_its_filename(
    tmp_path,
):
    session = _seat_transcript(tmp_path)
    _subagent(
        session, "a00b5e9d66f7be800", "toolu_bld01",
        {"sessionId": PARENT_ID, "agentId": "someoneelse"},
    )
    by_key = _reconcile_child_rows(tmp_path, session)
    assert by_key["agent=toolu_bld01"][5:] == [f"parent={PARENT_ID}"]


def test_reconcile_omits_child_when_the_transcript_session_differs_from_the_parent(
    tmp_path,
):
    session = _seat_transcript(tmp_path)
    _subagent(
        session, "a00b5e9d66f7be800", "toolu_bld01",
        {"sessionId": OTHER_ID, "agentId": "a00b5e9d66f7be800"},
    )
    by_key = _reconcile_child_rows(tmp_path, session)
    assert by_key["agent=toolu_bld01"][5:] == [f"parent={PARENT_ID}"]


def test_reconcile_omits_child_when_the_transcript_first_line_is_unreadable(tmp_path):
    session = _seat_transcript(tmp_path)
    _subagent(session, "a00b5e9d66f7be800", "toolu_bld01", None)
    by_key = _reconcile_child_rows(tmp_path, session)
    assert by_key["agent=toolu_bld01"][5:] == [f"parent={PARENT_ID}"]


def test_reconcile_lowercases_the_parent_taken_from_the_transcript_stem(tmp_path):
    session = tmp_path / "projects" / f"{PARENT_ID.upper()}.jsonl"
    session.parent.mkdir(parents=True)
    session.write_bytes(AGENT_FIXTURE.read_bytes())
    by_key = _reconcile_child_rows(tmp_path, session)
    assert by_key["agent=toolu_bld01"][5] == f"parent={PARENT_ID}"


def test_reconcile_rerun_over_rows_with_parent_and_child_appends_nothing(tmp_path):
    session = _seat_transcript(tmp_path)
    _subagent(
        session, "a00b5e9d66f7be800", "toolu_bld01",
        {"sessionId": PARENT_ID, "agentId": "a00b5e9d66f7be800"},
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    argv = ["--scratch", str(scratch), "--reconcile-transcript", str(session),
            "--reconcile-only"]
    spawn_ledger.main(argv)
    before = (scratch / "spawns.tsv").read_text()
    assert "child=a00b5e9d66f7be800" in before
    assert spawn_ledger.main(argv) == 0
    assert (scratch / "spawns.tsv").read_text() == before


def test_reconcile_reads_a_mixed_old_and_new_ledger(tmp_path):
    session = _seat_transcript(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text(
        HAND_REVIEW_ROW  # an old five-column hand row
        + "2026-09-29T09:00:00Z\told\tm\tkind=x\t-\texit=0\n"  # old six-column row
        + f"2026-09-29T09:30:00Z\tnew\tm\tkind=x\t-\texit=0\tparent={PARENT_ID}\n"
    )
    assert spawn_ledger.main(
        ["--scratch", str(scratch), "--reconcile-transcript", str(session),
         "--reconcile-only"]
    ) == 0
    rows = _rows(scratch)
    # The old hand row claims the review call; only the build call is appended.
    assert len(rows) == 4
    assert rows[3][4] == "agent=toolu_bld01"
    assert rows[3][5] == f"parent={PARENT_ID}"


# ---------------------------------------------------------------------------
# Visible wording: the word "secondary", never the runtime's own name
# ---------------------------------------------------------------------------


def test_help_text_says_secondary_and_the_sessions_root():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], check=False, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    text = " ".join(result.stdout.split())
    for wanted in (
        "Transcript harness to read (default: secondary)",
        "A secondary id accepts provider/model selectors",
        "The launching seat's own secondary session JSONL under <sessions root>/<cwd>/.",
        "Accept a --session path outside the sessions root (fixtures, tests)",
        "(the #358 launch-line interleave)",
    ):
        assert wanted in text, text
    for gone in ("OMP", "~" + "/.omp", "CU1-codex-r1", "default: omp"):
        assert gone not in text, (gone, text)


def test_unpinned_and_windowless_model_refusals_say_secondary(monkeypatch, capsys):
    monkeypatch.setenv("LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_EXTENDED))
    with pytest.raises(SystemExit) as exc_info:
        spawn_ledger.resolve_context_limit("claude-opus-5", harness="omp")
    assert exc_info.value.code == spawn_ledger.EXIT_REFUSED
    assert capsys.readouterr().err == (
        "spawn_ledger.py: --model 'claude-opus-5' is not a pinned secondary model id "
        "(launch_seat_model_unpinned)\n"
    )
    with pytest.raises(SystemExit) as exc_info:
        spawn_ledger.resolve_context_limit("fixture/absent-window", harness="omp")
    assert exc_info.value.code == spawn_ledger.EXIT_REFUSED
    err = capsys.readouterr().err
    assert err.startswith(
        "spawn_ledger.py: secondary model 'fixture/absent-window' has no usable context window ("
    ), err
    assert err.endswith("; launch_seat_model_window_unknown)\n"), err


# ---------------------------------------------------------------------------
# The secondary harness value comes from the engine adapter
# ---------------------------------------------------------------------------


def _quartz_adapter(engine):
    """Rename the scratch adapter's driving surface to a made-up name.

    The engine fixture answers the value the old literal held, so only a
    renamed surface can show the value is read from the adapter.
    """
    for old, new in (
        ('SURFACES = ("omp", "codex")', 'SURFACES = ("quartz", "codex")'),
        ('    if surface != "omp":\n', '    if surface != "quartz":\n'),
        ('"driving_surface": "omp"}', '"driving_surface": "quartz"}'),
    ):
        assert engine.source.count(old) == 1, f"adapter fixture drifted: {old!r}"
        engine.source = engine.source.replace(old, new)
    engine.pin()


def _record_adapter_calls(monkeypatch, *, delegate=True):
    calls = []
    real = spawn_ledger.lane_engine_identity.engine_call

    def recording(entry, operation, request):
        calls.append((entry, operation, dict(request)))
        if not delegate:
            raise ValueError("adapter called on a path that must not call it")
        return real(entry, operation, request)

    monkeypatch.setattr(spawn_ledger.lane_engine_identity, "engine_call", recording)
    return calls


def _secondary_argv(scratch, session, harness, model="openai-codex/gpt-5.6-sol"):
    argv = ["--scratch", str(scratch), "--session", str(session), "--allow-path",
            "--model", model, "--kind", "ROLL"]
    if harness is not None:
        argv[:0] = ["--harness", harness]
    return argv


def test_secondary_harness_value_and_catalog_surface_come_from_the_adapter(
    real_engine, tmp_path, monkeypatch, capsys
):
    _quartz_adapter(real_engine)
    monkeypatch.setenv("LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_STANDARD))
    calls = _record_adapter_calls(monkeypatch)

    assert spawn_ledger.resolve_context_window("openai-codex/gpt-5.6-sol", "quartz") == 272_000
    catalog_surfaces = [request["surface"] for _entry, operation, request in calls
                        if operation in ("catalog", "catalog_decode")]
    assert catalog_surfaces == ["quartz"], "the catalog request must carry the adapter's surface"

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    session = _write_session(tmp_path / "quartz.jsonl", [280_000])
    assert spawn_ledger.main(_secondary_argv(scratch, session, "quartz")) == spawn_ledger.EXIT_CROSSED
    assert _handoff_limit(_ledger_lines(scratch)) == 272_000

    capsys.readouterr()
    refused = tmp_path / "refused"
    refused.mkdir()
    with pytest.raises(SystemExit) as caught:
        spawn_ledger.main(_secondary_argv(refused, session, "omp"))
    assert caught.value.code == spawn_ledger.EXIT_REFUSED
    assert "launch_seat_harness_invalid" in capsys.readouterr().err, (
        "a value the adapter does not report must be refused by name"
    )
    assert _ledger_lines(refused) == []


def test_import_help_spawn_line_and_claude_paths_never_call_the_adapter(
    tmp_path, monkeypatch, capsys
):
    calls = _record_adapter_calls(monkeypatch, delegate=False)

    import importlib.util
    spec = importlib.util.spec_from_file_location("_names1_inert_spawn", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    assert calls == [], "import must not call the adapter"

    with pytest.raises(SystemExit) as caught:
        spawn_ledger.main(["--help"])
    assert caught.value.code == 0
    assert "--harness" in capsys.readouterr().out
    assert calls == [], "--help must not call the adapter"

    spawns = tmp_path / "spawns"
    spawns.mkdir()
    assert spawn_ledger.main(
        ["--scratch", str(spawns), "--spawn-line", "row\tmodel"]
    ) == spawn_ledger.EXIT_OK
    assert calls == [], "--spawn-line must not call the adapter"

    transcript = _write_claude_session(
        tmp_path / f"{CLAUDE_SESSION_A}.jsonl", [{"input_tokens": 42}]
    )
    monkeypatch.setenv("CLAUDE_TRANSCRIPT_PATH", str(transcript))
    claude = tmp_path / "claude"
    claude.mkdir()
    assert spawn_ledger.main(
        _claude_context_args(claude) + ["--model", "claude-opus-5-5"]
    ) == spawn_ledger.EXIT_OK
    assert "context=42" in _ledger_lines(claude)[0]
    assert calls == [], "--harness claude must not call the adapter"


@pytest.mark.parametrize(
    ("harness", "model", "token"),
    [
        ("omp", "openai-codex/gpt-5.6-sol", "launch_seat_model_window_unknown"),
        ("omp", "claude-opus-5", "launch_seat_model_unpinned"),
        ("quartz", "openai-codex/gpt-5.6-sol", "launch_seat_model_window_unknown"),
    ],
)
def test_unavailable_adapter_refuses_secondary_harness_without_claude_fallback(
    real_engine, tmp_path, monkeypatch, capsys, harness, model, token
):
    monkeypatch.setenv("LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_STANDARD))
    real_engine.declaration.unlink()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    session = _write_session(tmp_path / "seat.jsonl", [150_000])

    with pytest.raises(SystemExit) as caught:
        spawn_ledger.main(_secondary_argv(scratch, session, harness, model))
    captured = capsys.readouterr()
    assert caught.value.code == spawn_ledger.EXIT_REFUSED
    assert token in captured.err
    assert "usage:" not in captured.err
    assert _ledger_lines(scratch) == [], "an unavailable adapter must record no context line"


@pytest.mark.parametrize(
    ("harness", "model", "limit"),
    [
        ("omp", "openai-codex/gpt-5.6-sol", 272_000),
        (None, "claude-opus-5", 200_000),
    ],
    ids=["explicit-secondary", "omitted"],
)
def test_real_adapter_keeps_window_and_stop_numbers(
    tmp_path, monkeypatch, harness, model, limit
):
    monkeypatch.setenv("LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_STANDARD))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    session = _write_session(tmp_path / "seat.jsonl", [280_000])

    assert spawn_ledger.main(_secondary_argv(scratch, session, harness, model)) == (
        spawn_ledger.EXIT_CROSSED
    )
    assert _handoff_limit(_ledger_lines(scratch)) == limit


def test_real_adapter_keeps_secondary_rails(monkeypatch):
    monkeypatch.setenv("LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_STANDARD))
    assert spawn_ledger.resolve_context_window("openai-codex/gpt-5.6-sol", "omp") == 272_000
    assert spawn_ledger.resolve_context_rails(
        "openai-codex/gpt-5.6-sol", kind="ROLL", harness="omp"
    ) == spawn_ledger.ContextRails(222_000, 272_000)
    monkeypatch.setenv("LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_EXTENDED))
    assert spawn_ledger.resolve_context_rails(
        "openai-codex/gpt-5.6-sol", kind="ROLL", harness="omp"
    ) == spawn_ledger.ContextRails(300_000, 360_000)


@pytest.mark.parametrize("harness", ["", "OMP", " omp", "omp ", "Claude", "claude ", "omp\n"])
def test_harness_near_misses_are_refused_by_name(tmp_path, monkeypatch, capsys, harness):
    """The accepted values are exactly `claude` and the adapter's surface."""
    monkeypatch.setenv("LAUNCH_SEAT_OMP_CATALOG", str(FIXTURE_OMP_CATALOG_STANDARD))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    session = _write_session(tmp_path / "seat.jsonl", [280_000])

    with pytest.raises(SystemExit) as caught:
        spawn_ledger.main(_secondary_argv(scratch, session, harness))
    assert caught.value.code == spawn_ledger.EXIT_REFUSED
    assert "launch_seat_harness_invalid" in capsys.readouterr().err
    assert _ledger_lines(scratch) == []
