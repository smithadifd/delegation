"""close_ask_rail.py (CS10): a close asks nothing more once its escalation
review has started.

Seams under test:

  iter_tool_uses(text)            parsing seam — a session JSONL's raw text
                                   in, its ORDERED top-level tool-use events
                                   out (name + subagent_type); a sidechain
                                   line is excluded through the strict
                                   `isSidechain is True` guard.
  check_close_ask_rail(events)    accounting seam (pass/violate) — the pure
                                   core: FAILs when the escalation-review
                                   marker is absent (fail-closed) or an
                                   `AskUserQuestion` follows it; PASSes
                                   otherwise.
  _resolve_session_path(...)      the CLI's REFUSE boundary (D3, the CO4
                                   sibling-guard rule) — containment under
                                   `~/.claude/projects/`, `--allow-path` the
                                   fixture escape, wired like
                                   `omp_error_ledger.py`'s own guard.
  _main(argv)                     CLI seam, wired the same way as
                                   `stamp_first_rail.py`'s (PASS/FAIL/REFUSE,
                                   exit 0/1/2).

This row's own OUTCOME requires three fixtures over the accounting seam:

  (1) none-after     → PASS
  (2) one-after       → FAIL, naming the offending call
  (3) marker-absent   → FAIL closed (no boundary to verify against)

Plus the CO4 REFUSE requirement over the CLI seam: a path outside
`~/.claude/projects/` is refused (exit 2) unless `--allow-path` is given.

Transcript lines use the real on-disk `message.content` tool-use shape rather
than a reduced hand-rolled event, so the parser still crosses the same boundary
as a caller.
"""

from __future__ import annotations

import os
import json
import subprocess
import sys
from pathlib import Path

import close_ask_rail as rail

SCRIPT = Path(rail.__file__)


def tool_use_line(
    tool_id, name, input_, timestamp, *, msg_id=None, session_id="sess-0",
    sidechain=False
):
    return json.dumps({
        "type": "assistant",
        "timestamp": timestamp,
        "sessionId": session_id,
        "requestId": "req_" + (msg_id or tool_id),
        "isSidechain": bool(sidechain),
        "message": {
            "id": msg_id or tool_id,
            "role": "assistant",
            "model": "claude-opus-5",
            "stop_reason": "tool_use",
            "usage": {
                "input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "output_tokens": 0,
            },
            "content": [
                {"type": "tool_use", "id": tool_id, "name": name, "input": input_}
            ],
        },
    })

MARKER = tool_use_line(
    "toolu_marker", "Agent", {"subagent_type": "close-escalation-reviewer"}, "2026-09-11T00:00:00.000Z"
)
ASK = tool_use_line("toolu_ask", "AskUserQuestion", {"questions": []}, "2026-09-11T00:00:05.000Z")
BASH = tool_use_line("toolu_bash", "Bash", {"command": "echo hi"}, "2026-09-11T00:00:01.000Z")


def _run(path: Path, *, allow_path: bool = True, env: dict | None = None, ledger: Path | None = None):
    cmd = [sys.executable, str(SCRIPT)]
    if allow_path:
        cmd.append("--allow-path")
    if ledger is not None:
        cmd.extend(["--spawn-ledger", str(ledger)])
    cmd.append(str(path))
    return subprocess.run(cmd, check=False, capture_output=True, text=True, env=env)


# ---------------------------------------------------------------------------
# (a) iter_tool_uses — the parsing seam
# ---------------------------------------------------------------------------


def test_a_extracts_tool_use_names_in_line_order():
    text = "\n".join([BASH, MARKER, ASK])
    events = rail.iter_tool_uses(text)
    assert [e.name for e in events] == ["Bash", "Agent", "AskUserQuestion"]


def test_a_captures_subagent_type_off_the_agent_call():
    events = rail.iter_tool_uses(MARKER)
    assert events[0].subagent_type == "close-escalation-reviewer"


def test_a_blank_and_malformed_json_lines_are_skipped_not_raised():
    text = "\n".join(["", "not json at all {", MARKER])
    events = rail.iter_tool_uses(text)
    assert [e.name for e in events] == ["Agent"]


def test_a_a_sidechain_tool_use_is_excluded():
    """A sub-agent's own inlined thread (`isSidechain: true`) is not this
    session's own action."""
    side_ask = tool_use_line(
        "toolu_side", "AskUserQuestion", {"questions": []}, "2026-09-11T00:00:06.000Z", sidechain=True
    )
    events = rail.iter_tool_uses("\n".join([MARKER, side_ask]))
    assert [e.name for e in events] == ["Agent"]


def test_a_a_non_tool_use_content_block_is_ignored():
    import json

    text_only = json.dumps(
        {
            "type": "assistant",
            "isSidechain": False,
            "message": {"role": "assistant", "content": [{"type": "text", "text": "hello"}]},
        }
    )
    events = rail.iter_tool_uses(text_only)
    assert events == []


# ---------------------------------------------------------------------------
# (b) check_close_ask_rail — the accounting seam, this row's three fixtures
# ---------------------------------------------------------------------------


def test_b_1_none_after_the_marker_passes():
    events = rail.iter_tool_uses("\n".join([BASH, MARKER, BASH]))
    passed, violations = rail.check_close_ask_rail(events)
    assert passed is True
    assert violations == []


def test_b_2_one_after_the_marker_fails_naming_it():
    events = rail.iter_tool_uses("\n".join([BASH, MARKER, ASK]))
    passed, violations = rail.check_close_ask_rail(events)
    assert passed is False
    assert len(violations) == 1
    assert "AskUserQuestion" in violations[0]
    assert "#2" in violations[0]  # the ask's own event index


def test_b_3_marker_absent_fails_closed():
    events = rail.iter_tool_uses("\n".join([BASH, BASH]))
    passed, violations = rail.check_close_ask_rail(events)
    assert passed is False
    assert "no close-escalation-reviewer spawn" in violations[0]


def test_b_marker_absent_still_fails_even_with_no_ask_at_all():
    """Fail-closed is not conditioned on there being anything else to flag —
    an empty transcript FAILs too, the same as any other marker-absent case."""
    passed, violations = rail.check_close_ask_rail([])
    assert passed is False


def test_b_two_asks_after_the_marker_are_both_named():
    events = rail.iter_tool_uses("\n".join([MARKER, ASK, BASH, ASK]))
    passed, violations = rail.check_close_ask_rail(events)
    assert passed is False
    assert len(violations) == 2


def test_b_an_ask_before_the_marker_never_counts():
    """The rule guards what happens AFTER the escalation-review election —
    an ask that precedes it (any earlier structured election in the
    sitting) is out of this rail's scope entirely."""
    events = rail.iter_tool_uses("\n".join([ASK, MARKER, BASH]))
    passed, violations = rail.check_close_ask_rail(events)
    assert passed is True
    assert violations == []


def test_b_only_the_first_marker_counts_as_the_boundary():
    """A delta re-run (§ 3b's own second-spawn rule) may call the reviewer
    twice in one sitting; the FIRST spawn is still the boundary — nothing
    before the LAST one is retroactively exempted."""
    events = rail.iter_tool_uses("\n".join([MARKER, BASH, MARKER, ASK]))
    passed, violations = rail.check_close_ask_rail(events)
    assert passed is False
    assert len(violations) == 1


# ---------------------------------------------------------------------------
# (c) CLI / REFUSE seam — the CO4 sibling-guard rule
# ---------------------------------------------------------------------------


def test_c_cli_passes_on_a_clean_transcript(tmp_path):
    p = tmp_path / "sess.jsonl"
    p.write_text("\n".join([BASH, MARKER, BASH]) + "\n", encoding="utf-8")
    result = _run(p)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("PASS")


def test_c_cli_fails_on_an_ask_after_the_marker(tmp_path):
    p = tmp_path / "sess.jsonl"
    p.write_text("\n".join([MARKER, ASK]) + "\n", encoding="utf-8")
    result = _run(p)
    assert result.returncode == 1
    assert result.stdout.startswith("FAIL")
    assert "AskUserQuestion" in result.stdout


def test_c_cli_fails_closed_on_a_marker_absent_transcript(tmp_path):
    p = tmp_path / "sess.jsonl"
    p.write_text(BASH + "\n", encoding="utf-8")
    result = _run(p)
    assert result.returncode == 1
    assert result.stdout.startswith("FAIL")


def test_c_cli_refuses_path_outside_claude_projects_without_allow_path(tmp_path):
    outsider = tmp_path / "not-a-session.jsonl"
    outsider.write_text(MARKER + "\n", encoding="utf-8")
    result = _run(outsider, allow_path=False)
    assert result.returncode == 2
    assert "REFUSE" in result.stdout
    assert str(outsider) in result.stderr or str(outsider) in result.stdout


def test_c_allow_path_accepts_a_fixture_outside_claude_projects(tmp_path):
    p = tmp_path / "sess.jsonl"
    p.write_text("\n".join([BASH, MARKER]) + "\n", encoding="utf-8")
    result = _run(p, allow_path=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("PASS")


def test_c_accepts_a_path_under_a_configured_home_claude_projects(tmp_path):
    """Hermetic: HOME is patched via the child's env to a scratch directory
    under tmp_path — never the real account home, matching
    `omp_error_ledger.py`'s own test convention (F1)."""
    fake_home = tmp_path / "fake-home"
    sessions = fake_home / ".claude" / "projects" / "-fake-project"
    sessions.mkdir(parents=True)
    env = {**os.environ, "HOME": str(fake_home)}

    p = sessions / "sess.jsonl"
    p.write_text("\n".join([BASH, MARKER]) + "\n", encoding="utf-8")
    result = _run(p, allow_path=False, env=env)
    assert result.returncode == 0, result.stderr


def test_c_refuses_a_symlink_under_the_root_whose_target_is_outside(tmp_path):
    fake_home = tmp_path / "fake-home"
    sessions = fake_home / ".claude" / "projects"
    sessions.mkdir(parents=True)
    env = {**os.environ, "HOME": str(fake_home)}

    outside_target = tmp_path / "elsewhere" / "outside.jsonl"
    outside_target.parent.mkdir(parents=True)
    outside_target.write_text(BASH + "\n", encoding="utf-8")

    link = sessions / "escape.jsonl"
    link.symlink_to(outside_target)

    result = _run(link, allow_path=False, env=env)
    assert result.returncode == 2
    assert "REFUSE" in result.stdout


def test_c_refuses_non_utf8_binary_content():
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as fh:
        fh.write(b"\xff\xfe\x00garbage")
        path = Path(fh.name)
    try:
        result = _run(path, allow_path=True)
        assert result.returncode == 2
        assert "REFUSE" in result.stdout
    finally:
        path.unlink()


def test_c_refuses_a_missing_path():
    result = _run(Path("/nonexistent/does-not-exist.jsonl"), allow_path=True)
    assert result.returncode == 2
    assert "REFUSE" in result.stdout


def test_c_exit_codes_are_three_distinct_values(tmp_path):
    pass_p = tmp_path / "pass.jsonl"
    pass_p.write_text(MARKER + "\n", encoding="utf-8")
    fail_p = tmp_path / "fail.jsonl"
    fail_p.write_text("\n".join([MARKER, ASK]) + "\n", encoding="utf-8")

    assert _run(pass_p).returncode == 0
    assert _run(fail_p).returncode == 1
    assert _run(tmp_path / "nope.jsonl", allow_path=False).returncode == 2


# OMP fixtures synthesize the close ledger's five columns and the task tool
# call shape serialized by the OMP host.
def _omp_line(timestamp: str, name: str = "bash", arguments: dict | None = None) -> str:
    return json.dumps({
        "type": "message", "timestamp": timestamp,
        "message": {"role": "assistant", "content": [
            {"type": "toolCall", "name": name, "arguments": arguments or {}}
        ]},
    })


def _omp_review_line(
    timestamp: str = "2026-09-22T22:09:29.780Z",
    name: str = "close-escalation-reviewer",
    agent: str = "reviewer",
) -> str:
    return _omp_line(timestamp, "task", {"tasks": [{"name": name, "agent": agent, "task": "review"}]})


def _ledger_line(
    role: str = "reviewer",
    agent: str = "agent://close-escalation-reviewer",
    timestamp: str = "2026-09-22T22:09:29.791Z",
) -> str:
    return "\t".join([timestamp, "close-escalation-reviewer",
                      "unused-model", role, agent])


def _omp_run(tmp_path: Path, ledger_lines: list[str] | None, *session_lines: str):
    session = tmp_path / "omp.jsonl"
    session.write_text("\n".join(session_lines) + "\n", encoding="utf-8")
    ledger = None
    if ledger_lines is not None:
        ledger = tmp_path / "spawns.tsv"
        ledger.write_text("\n".join(ledger_lines) + "\n", encoding="utf-8")
    return _run(session, ledger=ledger)


def test_omp_hand_written_ledger_without_review_tool_call_fails(tmp_path):
    result = _omp_run(tmp_path, [_ledger_line()], _omp_line("2026-09-22T22:10:00.000Z"))
    assert result.returncode == 1


def test_omp_ledger_reviewer_with_corroborating_task_passes(tmp_path):
    result = _omp_run(
        tmp_path,
        [_ledger_line()],
        _omp_review_line(),
        _omp_line("2026-09-22T22:10:00.000Z"),
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_omp_closeescalation_alias_passes(tmp_path):
    result = _omp_run(
        tmp_path,
        [_ledger_line("reviewer", "agent://CloseEscalation")],
        _omp_review_line(name="CloseEscalation"),
        _omp_line("2026-09-22T22:10:00.000Z"),
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_omp_corroborating_task_name_must_match_ledger(tmp_path):
    result = _omp_run(
        tmp_path,
        [_ledger_line()],
        _omp_review_line(name="CloseEscalation"),
    )
    assert result.returncode == 1
    assert (
        "uncorroborated spawn-ledger claim: no matching reviewer task "
        "tool call in this session host transcript (fail closed)"
    ) in result.stdout


def test_omp_ledger_claim_without_corroboration_has_distinct_failure(tmp_path):
    result = _omp_run(tmp_path, [_ledger_line()], _omp_line("2026-09-22T22:10:00.000Z"))
    assert result.returncode == 1
    assert (
        "uncorroborated spawn-ledger claim: no matching reviewer task "
        "tool call in this session host transcript (fail closed)"
    ) in result.stdout
    assert "no close-escalation-reviewer spawn found" not in result.stdout


def test_omp_ledger_then_ask_fails(tmp_path):
    result = _omp_run(
        tmp_path,
        [_ledger_line()],
        _omp_review_line(),
        _omp_line("2026-09-22T22:10:00.000Z", "ask"),
    )
    assert result.returncode == 1
    assert "ask after" in result.stdout


def test_omp_ridealongsweep_only_fails(tmp_path):
    result = _omp_run(tmp_path, [_ledger_line("task", "agent://RideAlongSweep")],
                      _omp_line("2026-09-22T22:10:00.000Z"))
    assert result.returncode == 1
    assert "no close-escalation-reviewer spawn found" in result.stdout


def test_omp_right_agent_wrong_role_fails(tmp_path):
    result = _omp_run(tmp_path, [_ledger_line("task")], _omp_review_line())
    assert result.returncode == 1


def test_omp_reviewer_wrong_agent_fails(tmp_path):
    result = _omp_run(
        tmp_path,
        [_ledger_line("reviewer", "agent://RideAlongSweep")],
        _omp_review_line(name="RideAlongSweep"),
    )
    assert result.returncode == 1


def test_omp_neither_marker_fails(tmp_path):
    result = _omp_run(tmp_path, None, _omp_line("2026-09-22T22:10:00.000Z"))
    assert result.returncode == 1
    assert "no close-escalation-reviewer spawn found" in result.stdout


def test_roll_shape_ledger_fails(tmp_path):
    roll = "\t".join(["2026-09-22T22:09:29.791Z", "RideAlongSweep", "unused-model",
                       "kind=task", "out=/tmp/review", "exit=0"])
    result = _omp_run(tmp_path, [roll], _omp_line("2026-09-22T22:10:00.000Z"))
    assert result.returncode == 1


def test_mixed_roll_shape_ledger_fails(tmp_path):
    roll = "\t".join(["2026-09-22T22:09:29.791Z", "RideAlongSweep", "unused-model",
                       "kind=task", "out=/tmp/review", "exit=0"])
    result = _omp_run(tmp_path, [_ledger_line(), roll],
                      _omp_review_line())
    assert result.returncode == 1


def test_omp_unordered_ask_fails(tmp_path):
    result = _omp_run(
        tmp_path,
        [_ledger_line()],
        _omp_review_line(),
        _omp_line("not-a-timestamp", "ask"),
    )
    assert result.returncode == 1
    assert "cannot establish ordering for a session host ask" in result.stdout


def test_omp_before_marker_ask_passes(tmp_path):
    result = _omp_run(
        tmp_path,
        [_ledger_line()],
        _omp_line("2026-09-22T22:00:00.000Z", "ask"),
        _omp_review_line(),
    )
    assert result.returncode == 0


def test_omp_ledger_timestamp_cannot_hide_post_review_ask(tmp_path):
    """One transcript: reviewer task host-recorded at 10:00, ask at 10:05.
    That is a real violation. An honest ledger timestamp (10:00) FAILs;
    bumping the actor-written ledger field to 10:10 must FAIL as well."""
    session_lines = (
        _omp_review_line("2026-09-22T10:00:00+00:00"),
        _omp_line("2026-09-22T10:05:00+00:00", "ask"),
    )
    honest_dir = tmp_path / "honest"
    bumped_dir = tmp_path / "bumped"
    honest_dir.mkdir()
    bumped_dir.mkdir()
    honest = _omp_run(
        honest_dir,
        [_ledger_line(timestamp="2026-09-22T10:00:00+00:00")],
        *session_lines,
    )
    bumped = _omp_run(
        bumped_dir,
        [_ledger_line(timestamp="2026-09-22T10:10:00+00:00")],
        *session_lines,
    )
    assert honest.returncode == 1
    assert honest.stdout.startswith("FAIL")
    assert "ask after escalation-review marker (2026-09-22T10:05:00+00:00)" in honest.stdout
    assert bumped.returncode == 1
    assert bumped.stdout.startswith("FAIL")
    assert "ask after escalation-review marker (2026-09-22T10:05:00+00:00)" in bumped.stdout


def test_omp_corroborated_reviewer_task_without_timestamp_fails_closed(tmp_path):
    result = _omp_run(
        tmp_path,
        [_ledger_line()],
        _omp_review_line(timestamp=""),
    )
    assert result.returncode == 1
    assert result.stdout.startswith("FAIL")
    assert "cannot establish ordering for a session host reviewer task" in result.stdout


def test_omp_spawn_ledger_outside_root_requires_allow_path(tmp_path):
    fake_home = tmp_path / "fake-home"
    session = fake_home / ".omp" / "agent" / "sessions" / "project" / "session.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(_omp_review_line() + "\n", encoding="utf-8")
    ledger = tmp_path / "outside" / "spawns.tsv"
    ledger.parent.mkdir()
    ledger.write_text(_ledger_line() + "\n", encoding="utf-8")
    env = {**os.environ, "HOME": str(fake_home)}

    refused = _run(session, allow_path=False, ledger=ledger, env=env)
    assert refused.returncode == 2
    assert "REFUSE" in refused.stdout
    assert str(ledger) in refused.stdout + refused.stderr

    accepted = _run(session, allow_path=True, ledger=ledger, env=env)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr


def test_omp_home_session_root_accepts_record_and_ledger(tmp_path):
    fake_home = tmp_path / "fake-home"
    root = fake_home / ".omp" / "agent" / "sessions"
    session = root / "project" / "session.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(_omp_review_line() + "\n", encoding="utf-8")
    ledger = root / "close-scratch" / "spawns.tsv"
    ledger.parent.mkdir()
    ledger.write_text(_ledger_line() + "\n", encoding="utf-8")
    result = _run(session, allow_path=False, ledger=ledger, env={**os.environ, "HOME": str(fake_home)})
    assert result.returncode == 0, result.stdout + result.stderr


def test_claude_marker_paths_keep_their_existing_behavior(tmp_path):
    clean = tmp_path / "clean.jsonl"
    clean.write_text(MARKER + "\n", encoding="utf-8")
    asked = tmp_path / "asked.jsonl"
    asked.write_text("\n".join([MARKER, ASK]) + "\n", encoding="utf-8")

    clean_result = _run(clean)
    asked_result = _run(asked)
    assert clean_result.returncode == 0
    assert clean_result.stdout.startswith("PASS")
    assert asked_result.returncode == 1
    assert "AskUserQuestion" in asked_result.stdout


def test_omp_ledger_with_and_without_parent_field_both_pass(tmp_path):
    parent = "parent=0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
    result = _omp_run(
        tmp_path,
        [_ledger_line(), _ledger_line(timestamp="2026-09-22T22:09:30.000Z") + "\t" + parent],
        _omp_review_line(),
        _omp_line("2026-09-22T22:10:00.000Z"),
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_omp_crlf_child_and_empty_child_are_both_optional_attribution_fields():
    base = _ledger_line()

    assert rail._close_ledger_fields(base + "\tparent=parent-id\tchild=child-id\r") == (
        base.split("\t")
    )
    assert rail._close_ledger_fields(base + "\tparent=parent-id\tchild=") == (
        base.split("\t")
    )


def test_roll_shape_ledger_with_parent_field_still_fails(tmp_path):
    roll = "\t".join(["2026-09-22T22:09:29.791Z", "RideAlongSweep", "unused-model",
                       "kind=task", "out=/tmp/review", "exit=0",
                       "parent=0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"])
    result = _omp_run(tmp_path, [roll], _omp_line("2026-09-22T22:10:00.000Z"))
    assert result.returncode == 1
    assert "not a five-column close ledger" in result.stdout + result.stderr
