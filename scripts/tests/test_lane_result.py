from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lane_result  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NONTERMINAL = FIXTURES / "lane-result-nonterminal.jsonl"
COMPLETED = FIXTURES / "lane-result-completed.jsonl"


def build(
    tmp_path: Path,
    raw: Path,
    handback: Path,
    started_at: float | None = None,
    kind: str = "build",
) -> dict:
    if started_at is None:
        started_at = time.time() - 100
    return lane_result.build_result(
        raw_path=raw,
        result_path=tmp_path / "run.json",
        output_path=tmp_path / "run.output.md",
        requested_model="m",
        exit_status=0,
        handback_path=handback,
        started_at=started_at,
        kind=kind,
    )


def test_no_terminal_turn_with_a_complete_handback_is_terminal(tmp_path: Path) -> None:
    handback = tmp_path / "handback"
    handback.mkdir()
    (handback / "handback.md").write_text("STATUS: DONE\nnotes\n", encoding="utf-8")

    envelope = build(tmp_path, NONTERMINAL, handback)

    assert envelope["completion_state"] == "terminal_handback"
    assert json.loads((tmp_path / "run.json").read_text())["completion_state"] == "terminal_handback"
    assert "STATUS: DONE" in (tmp_path / "run.output.md").read_text()


def test_blocked_status_also_counts_as_a_complete_handback(tmp_path: Path) -> None:
    handback = tmp_path / "handback"
    handback.mkdir()
    (handback / "handback.md").write_text("STATUS: BLOCKED\n", encoding="utf-8")

    assert build(tmp_path, NONTERMINAL, handback)["completion_state"] == "terminal_handback"


@pytest.mark.parametrize("content", [None, "no status line here\n", "", "STATUS: MAYBE\n"])
def test_no_terminal_turn_without_a_complete_handback_keeps_the_refusal(
    tmp_path: Path, content: str | None
) -> None:
    handback = tmp_path / "handback"
    if content is not None:
        handback.mkdir()
        (handback / "handback.md").write_text(content, encoding="utf-8")

    with pytest.raises(lane_result.Refusal) as caught:
        build(tmp_path, NONTERMINAL, handback)

    assert caught.value.token == "lane_return_nonterminal"
    assert not (tmp_path / "run.json").exists()


def test_unparseable_handback_keeps_the_refusal(tmp_path: Path) -> None:
    handback = tmp_path / "handback"
    handback.mkdir()
    (handback / "handback.md").write_bytes(b"STATUS: DONE\n\xff\xfe")

    with pytest.raises(lane_result.Refusal) as caught:
        build(tmp_path, NONTERMINAL, handback)

    assert caught.value.token == "lane_return_nonterminal"


def test_a_handback_does_not_rescue_other_refusals(tmp_path: Path) -> None:
    handback = tmp_path / "handback"
    handback.mkdir()
    (handback / "handback.md").write_text("STATUS: DONE\n", encoding="utf-8")

    with pytest.raises(lane_result.Refusal) as caught:
        build(tmp_path, FIXTURES / "lane-result-waiting.jsonl", handback)

    assert caught.value.token == "lane_return_waiting_only"


def test_a_terminal_turn_is_still_plainly_completed(tmp_path: Path) -> None:
    assert build(tmp_path, COMPLETED, tmp_path / "none")["completion_state"] == "completed"


def test_a_handback_older_than_the_run_start_is_refused(tmp_path: Path) -> None:
    handback = tmp_path / "handback"
    handback.mkdir()
    old = handback / "handback.md"
    old.write_text("STATUS: DONE\n", encoding="utf-8")
    started = time.time()
    os.utime(old, (started - 60, started - 60))

    with pytest.raises(lane_result.Refusal) as caught:
        build(tmp_path, NONTERMINAL, handback, started_at=started)

    assert caught.value.token == "lane_return_nonterminal"


def test_a_handback_written_after_the_run_start_is_terminal(tmp_path: Path) -> None:
    handback = tmp_path / "handback"
    handback.mkdir()
    fresh = handback / "handback.md"
    fresh.write_text("STATUS: DONE\n", encoding="utf-8")
    started = time.time()
    os.utime(fresh, (started + 5, started + 5))

    envelope = build(tmp_path, NONTERMINAL, handback, started_at=started)

    assert envelope["completion_state"] == "terminal_handback"


def test_unknown_start_time_never_rescues(tmp_path: Path) -> None:
    handback = tmp_path / "handback"
    handback.mkdir()
    (handback / "handback.md").write_text("STATUS: DONE\n", encoding="utf-8")

    with pytest.raises(lane_result.Refusal):
        lane_result.build_result(
            raw_path=NONTERMINAL,
            result_path=tmp_path / "run.json",
            output_path=tmp_path / "run.output.md",
            requested_model="m",
            exit_status=0,
            handback_path=handback,
        )


def test_a_review_run_is_never_rescued_by_a_fresh_handback(tmp_path: Path) -> None:
    handback = tmp_path / "handback"
    handback.mkdir()
    (handback / "handback.md").write_text("STATUS: DONE\n", encoding="utf-8")

    with pytest.raises(lane_result.Refusal) as caught:
        build(tmp_path, NONTERMINAL, handback, kind="review")

    assert caught.value.token == "lane_return_nonterminal"
    assert not (tmp_path / "run.json").exists()


@pytest.mark.parametrize("state", ["error", "failed"])
def test_structured_error_state_is_refused(tmp_path: Path, state: str) -> None:
    result = tmp_path / "result.json"
    result.write_text(json.dumps({"state": state, "message": "failed"}), encoding="utf-8")

    with pytest.raises(lane_result.Refusal) as caught:
        lane_result.validate_structured_result(result)

    assert caught.value.token == "lane_return_nonterminal"


@pytest.mark.parametrize(
    "payload",
    [
        {"error": {"message": "failed"}, "request_id": "r1"},
        {"errors": [{"message": "x"}]},
        {
            "request_id": "r1",
            "timestamp": "2026-10-02T00:00:00Z",
            "model": "m",
            "usage": {"unit": "tokens"},
        },
    ],
    ids=["error-with-id", "errors-list", "metadata-only"],
)
def test_structured_error_or_metadata_without_output_is_nonterminal(tmp_path: Path, payload: dict) -> None:
    result = tmp_path / "result.json"
    result.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(lane_result.Refusal) as caught:
        lane_result.validate_structured_result(result)

    assert caught.value.token == "lane_return_nonterminal", f"accepted non-output payload: {payload}"


def test_structured_summary_is_output(tmp_path: Path) -> None:
    result = tmp_path / "result.json"
    result.write_text(json.dumps({"summary": "completed", "request_id": "r1"}), encoding="utf-8")

    lane_result.validate_structured_result(result)


def test_retry_count_is_recorded_in_envelope(tmp_path: Path) -> None:
    env_zero = lane_result.build_result(
        raw_path=COMPLETED,
        result_path=tmp_path / "run0.json",
        output_path=tmp_path / "run0.output.md",
        requested_model="m",
        exit_status=0,
        handback_path=tmp_path / "none",
        retry=0,
    )
    assert env_zero["retry"] == 0
    saved_zero = json.loads((tmp_path / "run0.json").read_text(encoding="utf-8"))
    assert saved_zero["retry"] == 0

    env_one = lane_result.build_result(
        raw_path=COMPLETED,
        result_path=tmp_path / "run1.json",
        output_path=tmp_path / "run1.output.md",
        requested_model="m",
        exit_status=0,
        handback_path=tmp_path / "none",
        retry=1,
    )
    assert env_one["retry"] == 1
    saved_one = json.loads((tmp_path / "run1.json").read_text(encoding="utf-8"))
    assert saved_one["retry"] == 1

    env_default = lane_result.build_result(
        raw_path=COMPLETED,
        result_path=tmp_path / "run_def.json",
        output_path=tmp_path / "run_def.output.md",
        requested_model="m",
        exit_status=0,
        handback_path=tmp_path / "none",
    )
    assert "retry" not in env_default
    saved_def = json.loads((tmp_path / "run_def.json").read_text(encoding="utf-8"))
    assert "retry" not in saved_def


@pytest.mark.parametrize("reason", ["committed", "handback", "substantive output", "exhausted"])
def test_no_retry_reason_is_recorded_in_envelope(tmp_path: Path, reason: str) -> None:
    env = lane_result.build_result(
        raw_path=COMPLETED,
        result_path=tmp_path / f"run_{reason}.json",
        output_path=tmp_path / f"run_{reason}.output.md",
        requested_model="m",
        exit_status=75,
        handback_path=tmp_path / "none",
        retry=1,
        no_retry_reason=reason,
    )
    assert env["no_retry_reason"] == reason
    assert env["retry_reason"] == reason
    assert env["retry"] == 1
    assert env["completion_state"] == "failed"
    saved = json.loads((tmp_path / f"run_{reason}.json").read_text(encoding="utf-8"))
    assert saved["no_retry_reason"] == reason
    assert saved["retry_reason"] == reason
    assert saved["retry"] == 1


def test_has_substantive_raw_output_detects_assistant_verdict(tmp_path: Path) -> None:
    cap_only = tmp_path / "cap_only.jsonl"
    cap_only.write_text(
        '{"type":"error","message":"Selected model is at capacity. Please try a different model."}\n'
        '{"type":"turn.failed","error":{"message":"Selected model is at capacity. Please try a different model."}}\n',
        encoding="utf-8",
    )
    assert not lane_result.has_substantive_raw_output(cap_only)

    term_cap = tmp_path / "term_cap.jsonl"
    term_cap.write_text(
        '{"type":"agent_end","isTerminal":true,"messages":[{"role":"assistant","stopReason":"error","content":[{"type":"text","text":"Selected model is at capacity. Please try a different model."}]}]}\n',
        encoding="utf-8",
    )
    assert not lane_result.has_substantive_raw_output(term_cap)

    wait_cap = tmp_path / "wait_cap.jsonl"
    wait_cap.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"Working..."}]}}\n'
        '{"type":"turn.failed","error":{"message":"Selected model is at capacity. Please try a different model."}}\n',
        encoding="utf-8",
    )
    assert not lane_result.has_substantive_raw_output(wait_cap)

    verdict_cap = tmp_path / "verdict_cap.jsonl"
    verdict_cap.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"VERDICT: REQUEST_CHANGES\\nFound 1 bug."}],"provider":"openai-codex","model":"gpt-5.6-sol"}}\n'
        '{"type":"turn.failed","error":{"message":"Selected model is at capacity. Please try a different model."}}\n',
        encoding="utf-8",
    )
    assert lane_result.has_substantive_raw_output(verdict_cap)

    chatter_cap = tmp_path / "chatter_cap.jsonl"
    chatter_cap.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"I\'ll analyze the diff and report review findings."}],"provider":"openai-codex","model":"gpt-5.6-sol"}}\n'
        '{"type":"turn.failed","error":{"message":"Selected model is at capacity. Please try a different model."}}\n',
        encoding="utf-8",
    )
    assert not lane_result.has_substantive_raw_output(chatter_cap)

    lower_verdict_cap = tmp_path / "lower_verdict_cap.jsonl"
    lower_verdict_cap.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"verdict: approve\\nAll good."}],"provider":"openai-codex","model":"gpt-5.6-sol"}}\n'
        '{"type":"turn.failed","error":{"message":"Selected model is at capacity. Please try a different model."}}\n',
        encoding="utf-8",
    )
    assert lane_result.has_substantive_raw_output(lower_verdict_cap)

    json_verdict_cap = tmp_path / "json_verdict_cap.jsonl"
    json_verdict_cap.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"{\\"verdict\\": \\"APPROVE\\", \\"findings\\": []}"}],"provider":"openai-codex","model":"gpt-5.6-sol"}}\n'
        '{"type":"turn.failed","error":{"message":"Selected model is at capacity. Please try a different model."}}\n',
        encoding="utf-8",
    )
    assert lane_result.has_substantive_raw_output(json_verdict_cap)


def test_has_substantive_raw_output_detects_fenced_verdict_with_brace_in_string(
    tmp_path: Path,
) -> None:
    """A fenced JSON verdict containing a literal '}' and trailing fence text must parse."""
    raw = tmp_path / "brace_verdict.jsonl"
    raw.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"```json\\n{\\"verdict\\": \\"APPROVE}\\", \\"findings\\": []}\\ntrailing fence text\\n```"}],"provider":"openai-codex","model":"gpt-5.6-sol"}}\n'
        '{"type":"turn.failed","error":{"message":"Selected model is at capacity. Please try a different model."}}\n',
        encoding="utf-8",
    )
    assert lane_result.has_substantive_raw_output(raw)


def test_has_substantive_raw_output_detects_verdict_with_trailing_narration(
    tmp_path: Path,
) -> None:
    """A leading verdict dict followed by trailing text must still parse."""
    raw = tmp_path / "trailing_verdict.jsonl"
    raw.write_text(
        '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"{\\"verdict\\": \\"APPROVE\\", \\"findings\\": []}\\nTrailing narration."}],"provider":"openai-codex","model":"gpt-5.6-sol"}}\n'
        '{"type":"turn.failed","error":{"message":"Selected model is at capacity. Please try a different model."}}\n',
        encoding="utf-8",
    )
    assert lane_result.has_substantive_raw_output(raw)


def test_handback_snapshot_and_change_detection(tmp_path: Path) -> None:
    hb_dir = tmp_path / "handback"
    hb_dir.mkdir()
    snap = lane_result.snapshot_handback(hb_dir)
    assert snap == {}
    assert not lane_result.check_handback_changed(hb_dir, snap)

    stale = hb_dir / "stale.md"
    stale.write_text("STATUS: DONE\nold report\n", encoding="utf-8")
    snap_with_stale = lane_result.snapshot_handback(hb_dir)
    assert "stale.md" in snap_with_stale
    assert not lane_result.check_handback_changed(hb_dir, snap_with_stale)

    stale.write_text("STATUS: DONE\nold report with more text\n", encoding="utf-8")
    assert lane_result.check_handback_changed(hb_dir, snap_with_stale)

    snap_after_mod = lane_result.snapshot_handback(hb_dir)
    new_file = hb_dir / "new.md"
    new_file.write_text("STATUS: BLOCKED\n", encoding="utf-8")
    assert lane_result.check_handback_changed(hb_dir, snap_after_mod)

    snap_after_new = lane_result.snapshot_handback(hb_dir)
    zero_file = hb_dir / "zero.md"
    zero_file.touch()
    assert not lane_result.check_handback_changed(hb_dir, snap_after_new)


LANE_RESULT = Path(lane_result.__file__)


def _run_cli(tmp_path: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        [sys.executable, "-I", str(LANE_RESULT), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )


def _refusal_sidecar(tmp_path: Path) -> Path:
    """The file build mode writes the refusal detail to, beside the result path."""
    return tmp_path / "run.json.refusal.txt"


def _build_cli(tmp_path: Path, raw: Path) -> "subprocess.CompletedProcess[str]":
    handback = tmp_path / "handback"
    handback.mkdir(exist_ok=True)
    return _run_cli(
        tmp_path,
        "--raw", str(raw),
        "--result", str(tmp_path / "run.json"),
        "--output", str(tmp_path / "run.output.md"),
        "--requested-model", "m",
        "--exit-status", "0",
        "--handback", str(handback),
        "--kind", "build",
    )


def test_malformed_event_json_refusal_names_path_and_parse_error(tmp_path: Path) -> None:
    raw = tmp_path / "run.events.jsonl"
    bad_line = '{"type": "agent_end", '
    raw.write_text('{"type": "turn_start"}\n' + bad_line + "\n", encoding="utf-8")
    try:
        json.loads((bad_line + "\n").encode())
    except json.JSONDecodeError as exc:
        parse_error = str(exc)

    completed = _build_cli(tmp_path, raw)

    assert completed.returncode == 81, completed.stderr
    assert completed.stdout == "lane_return_malformed_json\n"
    assert completed.stderr == ""
    detail = _refusal_sidecar(tmp_path).read_text(encoding="utf-8")
    assert detail.startswith("lane_result: lane_return_malformed_json: ")
    assert str(raw) in detail
    assert "line 2" in detail
    assert parse_error in detail


def test_non_object_event_refusal_names_path(tmp_path: Path) -> None:
    raw = tmp_path / "run.events.jsonl"
    raw.write_text("[1, 2]\n", encoding="utf-8")

    completed = _build_cli(tmp_path, raw)

    assert completed.returncode == 81, completed.stderr
    assert completed.stdout == "lane_return_malformed_json\n"
    assert completed.stderr == ""
    detail = _refusal_sidecar(tmp_path).read_text(encoding="utf-8")
    assert str(raw) in detail
    assert "event is not a JSON object" in detail


def test_messages_not_a_list_refusal_names_path(tmp_path: Path) -> None:
    raw = tmp_path / "run.events.jsonl"
    raw.write_text(
        json.dumps({"type": "agent_end", "isTerminal": True, "messages": "nope"}) + "\n",
        encoding="utf-8",
    )

    completed = _build_cli(tmp_path, raw)

    assert completed.returncode == 81, completed.stderr
    assert completed.stdout == "lane_return_malformed_json\n"
    assert completed.stderr == ""
    detail = _refusal_sidecar(tmp_path).read_text(encoding="utf-8")
    assert str(raw) in detail
    assert "messages is not a list" in detail


def test_structured_result_malformed_json_refusal_names_path_and_parse_error(
    tmp_path: Path,
) -> None:
    result = tmp_path / "result.json"
    result.write_text("{not json", encoding="utf-8")
    try:
        json.loads("{not json")
    except json.JSONDecodeError as exc:
        parse_error = str(exc)

    completed = _run_cli(tmp_path, "--check-structured-result", str(result))

    assert completed.returncode == 81, completed.stderr
    assert completed.stdout == "lane_return_malformed_json\n"
    assert str(result) in completed.stderr
    assert parse_error in completed.stderr


def test_structured_result_non_object_refusal_names_path(tmp_path: Path) -> None:
    result = tmp_path / "result.json"
    result.write_text("[1]", encoding="utf-8")

    completed = _run_cli(tmp_path, "--check-structured-result", str(result))

    assert completed.returncode == 81, completed.stderr
    assert completed.stdout == "lane_return_malformed_json\n"
    assert str(result) in completed.stderr
    assert "not a JSON object" in completed.stderr


def test_refusal_without_detail_prints_only_the_token(tmp_path: Path) -> None:
    raw = tmp_path / "run.events.jsonl"
    raw.write_text("", encoding="utf-8")

    completed = _build_cli(tmp_path, raw)

    assert completed.returncode == 80, completed.stderr
    assert completed.stdout == "lane_return_empty\n"
    assert completed.stderr == ""
    assert not _refusal_sidecar(tmp_path).exists()


def protected_round(tmp_path):
    scratch = tmp_path / "scratch"
    directory = scratch / "handback/R-r2"
    directory.mkdir(parents=True)
    wt = tmp_path / "wt"
    wt.mkdir()
    record = scratch / "dispatch/R-r2.head"
    return record, directory, (record, "a"*40, scratch, [wt, wt / ".git", directory])


def test_protected_pair_complete_retry_never_recaptures(tmp_path):
    record, directory, args = protected_round(tmp_path)
    lane_result.publish_round(*args, "evidence-only", "b"*40)
    snapshot = record.with_suffix(".snapshot.json")
    baseline = snapshot.read_bytes()
    assert lane_result.read_round_record(record) == ("a"*40, "evidence-only", "b"*40)
    (directory / "handback-R.md").write_text("STATUS: DONE\n")
    lane_result.publish_round(*args, "evidence-only", "b"*40)
    assert snapshot.read_bytes() == baseline == b"{}"
    assert record.read_bytes() == ("a"*40 + "\nROUND KIND: evidence-only\nDIFF MAIN: " + "b"*40 + "\n").encode()


def test_stop_after_snapshot_cannot_be_repaired(tmp_path, monkeypatch):
    record, directory, args = protected_round(tmp_path)
    publish = lane_result._exclusive_publish
    def stop(path, data):
        if path == record:
            raise OSError("interrupted before head")
        publish(path, data)
    with monkeypatch.context() as patch:
        patch.setattr(lane_result, "_exclusive_publish", stop)
        with pytest.raises(OSError, match="interrupted"):
            lane_result.publish_round(*args, "evidence-only")
    snapshot = record.with_suffix(".snapshot.json")
    assert snapshot.read_bytes() == b"{}" and not record.exists()
    (directory / "handback-R.md").write_text("returned\n")
    with pytest.raises(ValueError, match="snapshot_incomplete"):
        lane_result.publish_round(*args, "evidence-only")
    assert snapshot.read_bytes() == b"{}" and not record.exists()


@pytest.mark.parametrize("bad", ["missing", "malformed", "symlink", "fifo", "directory", "unreadable"])
def test_existing_head_never_rescues_bad_protected_snapshot(tmp_path, bad):
    record, directory, args = protected_round(tmp_path)
    lane_result.publish_round(*args, "evidence-only")
    snapshot = record.with_suffix(".snapshot.json")
    snapshot.unlink()
    if bad == "malformed":
        snapshot.write_text('{"x.md": [true, 2]}')
    elif bad == "symlink":
        other = directory / "other"
        other.write_text("{}")
        snapshot.symlink_to(other)
    elif bad == "fifo":
        os.mkfifo(snapshot)
    elif bad == "directory":
        snapshot.mkdir()
    elif bad == "unreadable":
        snapshot.write_text("{}")
        snapshot.chmod(0)
    with pytest.raises(ValueError, match="snapshot_(incomplete|invalid)"):
        lane_result.publish_round(*args, "evidence-only")


@pytest.mark.parametrize("bad", ["symlink", "fifo", "directory", "unreadable", "bytes"])
def test_strict_capture_refuses_without_publishing_partial_pair(tmp_path, bad):
    record, directory, args = protected_round(tmp_path)
    (directory / "a.md").write_text("valid\n")
    path = directory / "z.md"
    if bad == "symlink":
        path.symlink_to(directory / "a.md")
    elif bad == "fifo":
        os.mkfifo(path)
    elif bad == "directory":
        path.mkdir()
    elif bad == "unreadable":
        path.write_text("secret\n")
        path.chmod(0)
    else:
        path.write_bytes(b"\xff")
    with pytest.raises(ValueError, match="snapshot_invalid"):
        lane_result.publish_round(*args, "evidence-only")
    assert not record.exists() and not record.with_suffix(".snapshot.json").exists()


@pytest.mark.parametrize("kind", ["code", "evidence-only"])
@pytest.mark.parametrize("main", ["", "b"*40])
def test_four_exact_launch_record_forms(tmp_path, kind, main):
    record, directory, args = protected_round(tmp_path)
    lane_result.publish_round(*args, kind, main)
    assert lane_result.read_round_record(record) == ("a"*40, kind, main)
    assert len(record.read_bytes()) <= 119


@pytest.mark.parametrize("tail", [
    b"", b"\r\n", b"\n\n", b"\nROUND KIND: code\n",
    b"\nround kind: evidence-only\n", b"\n ROUND KIND: evidence-only\n",
    b"\nROUND KIND: evidence-only \n",
    b"\nROUND KIND: evidence-only\nROUND KIND: evidence-only\n",
    b"\nDIFF MAIN: "+b"b"*40+b"\nROUND KIND: evidence-only\n",
    b"\nDIFF MAIN: "+b"B"*40+b"\n",
    b"\nDIFF MAIN: "+b"b"*40+b"\nDIFF MAIN: "+b"b"*40+b"\n",
])
def test_launch_record_near_misses_refuse(tmp_path, tail):
    path = tmp_path / "record"
    path.write_bytes(b"a"*40 + tail)
    with pytest.raises(ValueError, match="malformed"):
        lane_result.read_round_record(path)


def test_exclusive_publication_never_replaces_existing_bytes(tmp_path):
    path = tmp_path / "protected"
    path.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        lane_result._exclusive_publish(path, b"replacement")
    assert path.read_bytes() == b"original"


def test_both_launch_routes_race_one_protected_pair(tmp_path):
    record, directory, args = protected_round(tmp_path)
    commands = [
        [sys.executable, "-I", str(LANE_RESULT), "--publish-round", str(record),
         "--head", "a"*40, "--scratch", str(args[2]), "--roots", *map(str, args[3]),
         "--round-kind", "evidence-only", "--diff-main", main, "--prefix", prefix]
        for prefix, main in [("lane_launch", "b"*40), ("roll_queue", "c"*40)]
    ]
    children = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for cmd in commands]
    results = [(child.communicate(timeout=5), child.returncode) for child in children]
    assert sorted(rc for _, rc in results) == [0, 2]
    assert "round_head_conflict" in "".join(err for (_, err), _ in results)
    assert lane_result.read_round_record(record)[2] in ("b"*40, "c"*40)
    assert record.with_suffix(".snapshot.json").read_bytes() == b"{}"
