#!/usr/bin/env python3
"""Contract tests for scripts/seat_attrib.py on small synthetic transcripts."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "seat_attrib.py"

sys.path.insert(0, str(ROOT / "scripts"))
import seat_attrib  # noqa: E402


def usage(context: int, thinking: int | None = None) -> dict:
    out = {
        "input_tokens": 2,
        "cache_read_input_tokens": context - 2 - 100,
        "cache_creation_input_tokens": 100,
        "output_tokens": 10,
    }
    if thinking is not None:
        out["output_tokens_details"] = {"thinking_tokens": thinking}
    return out


def asst(rid: str, context: int, blocks: list, thinking: int | None = None, ts: str = "2026-10-20T03:00:00.000Z") -> dict:
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {"id": rid, "role": "assistant", "content": blocks, "usage": usage(context, thinking)},
    }


def tool_use(tid: str, name: str, inp: dict) -> dict:
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def result(tid: str, text: str, ts: str = "2026-10-20T03:00:01.000Z") -> dict:
    return {
        "type": "user",
        "timestamp": ts,
        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": text}]},
    }


def user_str(text: str) -> dict:
    return {"type": "user", "message": {"role": "user", "content": text}}


def write(tmp_path: Path, lines: list[dict]) -> Path:
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return path


def cls(report: dict, name: str) -> dict:
    for row in report["classes"]:
        if row["class"] == name:
            return row
    raise AssertionError(f"class {name} missing from {[r['class'] for r in report['classes']]}")


def sub(row: dict, name: str) -> dict:
    for s in row["sub"]:
        if s["class"] == name:
            return s
    raise AssertionError(f"sub {name} missing from {[s['class'] for s in row['sub']]}")


def test_dedupe_by_message_id_one_request_one_delta(tmp_path):
    # two JSONL lines share message.id m1 (thinking + tool_use): one request, one delta.
    lines = [
        asst("m1", 1000, [{"type": "thinking", "thinking": ""}]),
        asst("m1", 1000, [tool_use("t1", "Bash", {"command": "git status"})]),
        result("t1", "x" * 900),
        asst("m2", 1500, [{"type": "text", "text": "done"}]),
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    assert report["requests"] == 2
    assert report["tool_calls"] == 1
    assert report["birth_context"] == 1000
    assert report["final_context"] == 1500
    assert report["growth_tokens"] == 500


def test_delta_attributed_to_tool_and_bash_command_word(tmp_path):
    lines = [
        asst("m1", 1000, [tool_use("t1", "Bash", {"command": "git log -3"})]),
        result("t1", "y" * 4000),
        asst("m2", 2000, [tool_use("t2", "Read", {"file_path": "/a/b.md"})]),
        result("t2", "z" * 1000),
        asst("m3", 2100, [{"type": "text", "text": "ok"}]),
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    bash = cls(report, "tool_result:Bash")
    read = cls(report, "tool_result:Read")
    # delta 1000 is dominated by the 4000-char git result, delta 100 by the 1000-char read
    assert sub(bash, "git")["tokens"] > 900
    assert read["tokens"] > 80
    assert read["tokens"] < 110
    assert bash["tokens"] > read["tokens"]
    assert bash["count"] == 1 and read["count"] == 1


def test_one_delta_is_split_in_proportion_to_char_length(tmp_path):
    # tool_use inputs are tiny and identical; results are 3000 and 1000 chars.
    a = {"command": "ls"}
    b = {"file_path": "/x"}
    lines = [
        asst("m1", 1000, [tool_use("t1", "Bash", a), tool_use("t2", "Read", b)]),
        result("t1", "a" * 3000),
        result("t2", "b" * 1000),
        asst("m2", 2000, [{"type": "text", "text": ""}]),
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    chars = {
        "in_bash": len(json.dumps(a)),
        "in_read": len(json.dumps(b)),
        "res_bash": 3000,
        "res_read": 1000,
        "text": 0,
    }
    total = sum(chars.values())
    assert cls(report, "tool_result:Bash")["tokens"] == round(1000 * chars["res_bash"] / total)
    assert cls(report, "tool_result:Read")["tokens"] == round(1000 * chars["res_read"] / total)
    assert "split in proportion" in report["method"]


def test_thinking_uses_exact_tokens_before_the_proportional_split(tmp_path):
    lines = [
        asst("m1", 1000, [{"type": "thinking", "thinking": ""}, tool_use("t1", "Bash", {"command": "ls"})], thinking=300),
        result("t1", "q" * 5000),
        asst("m2", 2000, [{"type": "text", "text": "x"}]),
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    assert cls(report, "thinking")["tokens"] == 300
    assert cls(report, "tool_result:Bash")["tokens"] > 600


def notification(task_id: str) -> str:
    return f"<task-notification>\n<task-id>{task_id}</task-id>\n<status>completed</status>\n</task-notification>"


def test_notification_class_cross_session_class_and_duplicate_flag(tmp_path):
    lines = [
        asst("m1", 1000, [{"type": "text", "text": "a"}]),
        user_str(notification("abc")),
        asst("m2", 1100, [{"type": "text", "text": "a"}]),
        user_str(notification("abc")),
        user_str("Another Claude session sent a message: " + "m" * 200),
        asst("m3", 1400, [{"type": "text", "text": "a"}]),
        user_str(notification("def")),
        asst("m4", 1500, [{"type": "text", "text": "a"}]),
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    assert cls(report, "task_notification")["count"] == 3
    assert cls(report, "cross_session_message")["count"] == 1
    assert report["duplicate_notification_ids"] == ["abc"]
    assert report["flags"]["duplicate_notification"]["count"] == 1
    assert report["flags"]["duplicate_notification"]["tokens"] > 0


def test_spill_directory_read_and_review_output_read_are_flagged(tmp_path):
    spill = "/Users/x/.claude/projects/p/s/tool-results/abc.txt"
    review = "/work/EO18-review-r1.out"
    plain = "/work/notes.md"
    lines = [
        asst("m1", 1000, [tool_use("t1", "Read", {"file_path": spill})]),
        result("t1", "s" * 2000),
        asst("m2", 1600, [tool_use("t2", "Read", {"file_path": review})]),
        result("t2", "r" * 1000),
        asst("m3", 1900, [tool_use("t3", "Read", {"file_path": plain})]),
        result("t3", "p" * 500),
        asst("m4", 2000, [tool_use("t4", "Read", {"file_path": "/w/x.result.output.md"})]),
        result("t4", "o" * 100),
        asst("m5", 2050, [{"type": "text", "text": ""}]),
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    read = cls(report, "tool_result:Read")
    assert sub(read, "spill")["count"] == 1
    assert sub(read, "review-output")["count"] == 2
    assert sub(read, "other")["count"] == 1
    assert report["flags"]["spill_read"]["count"] == 1
    assert report["flags"]["spill_read"]["tokens"] > 400
    assert report["flags"]["review_read"]["count"] == 2


def test_overhead_is_median_growth_of_requests_without_tool_result(tmp_path):
    lines = [
        asst("m1", 1000, [{"type": "text", "text": "a"}]),
        user_str("hello"),
        asst("m2", 1100, [{"type": "text", "text": "a"}]),  # +100, no tool result
        user_str("hello"),
        asst("m3", 1400, [{"type": "text", "text": "a"}]),  # +300
        user_str("hello"),
        asst("m4", 1600, [{"type": "text", "text": "a"}]),  # +200
        asst("m5", 1600, [tool_use("t1", "Bash", {"command": "ls"})]),
        result("t1", "w" * 40000),
        asst("m6", 11600, [{"type": "text", "text": "a"}]),  # +10000 with a tool result: excluded
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    assert report["overhead_requests"] == 4
    assert report["overhead_per_request_tokens"] == 150.0
    # median of the three growths 100, 300, 200 and the 0 growth of m5 (m4 -> m5)


def test_negative_delta_is_not_counted_as_growth(tmp_path):
    lines = [
        asst("m1", 5000, [{"type": "text", "text": "a"}]),
        asst("m2", 2000, [{"type": "text", "text": "a"}]),
        asst("m3", 2300, [{"type": "text", "text": "a"}]),
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    assert report["growth_tokens"] == 300
    assert report["negative_delta_tokens"] == -3000


def test_wall_clock_minutes_and_cli_json_is_read_only(tmp_path):
    lines = [
        asst("m1", 1000, [{"type": "text", "text": "a"}], ts="2026-10-20T03:00:00.000Z"),
        asst("m2", 1100, [{"type": "text", "text": "a"}], ts="2026-10-20T03:30:00.000Z"),
    ]
    path = write(tmp_path, lines)
    before = sorted(p.name for p in tmp_path.iterdir())
    proc = subprocess.run([sys.executable, str(SCRIPT), str(path), "--json"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["wall_clock_minutes"] == 30.0
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    text = subprocess.run([sys.executable, str(SCRIPT), str(path)], capture_output=True, text=True)
    assert text.returncode == 0 and "% growth" in text.stdout


def test_missing_transcript_exits_2(tmp_path):
    proc = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "nope.jsonl")], capture_output=True, text=True)
    assert proc.returncode == 2
    assert "seat_attrib" in proc.stderr


@pytest.mark.parametrize(
    "command,word",
    [
        ("git -C /x status", "git"),
        ("cd /tmp && grep foo bar", "grep"),
        ("FOO=1 python3 x.py", "python3"),
        ("timeout 30 gh pr view", "gh"),
        ("/usr/bin/ls -la", "ls"),
    ],
)
def test_bash_first_word(command, word):
    assert seat_attrib.bash_first_word(command) == word


def test_bash_reads_of_review_output_are_flagged(tmp_path):
    lines = [
        asst("m1", 1000, [tool_use("t1", "Bash", {"command": "cat /work/EO18-review-r1.out"})]),
        result("t1", "r" * 2000),
        asst("m2", 2000, [tool_use("t2", "Bash", {"command": "sed -n 1,40p /w/x.result.output.md"})]),
        result("t2", "o" * 1000),
        asst("m3", 2500, [tool_use("t3", "Bash", {"command": "cat /work/notes.md"})]),
        result("t3", "n" * 500),
        asst("m4", 2600, [tool_use("t4", "Bash", {"command": "ls /work/EO18-review-r1.out"})]),
        result("t4", "l" * 100),
        asst("m5", 2700, [{"type": "text", "text": ""}]),
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    assert report["flags"]["review_read"]["count"] == 2
    assert report["flags"]["review_read"]["tokens"] > 1000


def test_sidechain_entries_do_not_extend_wall_clock(tmp_path):
    lines = [
        asst("m1", 1000, [{"type": "text", "text": "a"}], ts="2026-10-20T03:00:00.000Z"),
        asst("m2", 1100, [{"type": "text", "text": "a"}], ts="2026-10-20T03:01:00.000Z"),
        {"type": "assistant", "isSidechain": True, "timestamp": "2026-10-20T04:00:00.000Z",
         "message": {"id": "side", "content": [], "usage": usage(9000)}},
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    assert report["wall_clock_minutes"] == 1.0
    assert report["requests"] == 2


def test_repeated_message_id_later_in_file_adds_no_request(tmp_path):
    lines = [
        asst("m1", 1000, [{"type": "text", "text": "a"}]),
        asst("m2", 1100, [{"type": "text", "text": "a"}]),
        asst("m1", 1000, [{"type": "text", "text": "a"}]),
    ]
    report = seat_attrib.analyse(str(write(tmp_path, lines)))
    assert report["requests"] == 2
    assert report["final_context"] == 1100
