from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKIN = ROOT / "scripts" / "checkin.sh"


def run(*args: object, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(CHECKIN), *[str(a) for a in args]],
        text=True,
        capture_output=True,
        timeout=30,
        env=env,
    )


def lines(scratch: Path) -> list[str]:
    path = scratch / "checkins.md"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def seat_dirs(tmp_path: Path) -> tuple[Path, Path, Path]:
    director = tmp_path / "director"
    watch = tmp_path / "watch"
    director.mkdir()
    watch.mkdir()
    return director, watch, tmp_path / "seat.log"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def record_send(log: Path, watch: Path, n: int = 1) -> None:
    with log.open("a", encoding="utf-8") as fh:
        fh.write(
            f"2026-10-19T10:00:00 SendMessage ask-{n}.md "
            f"sha256={digest(watch / f'ask-{n}.md')}\n"
        )


def blocking(
    director: Path,
    watch: Path,
    log: Path,
    ask: str,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return run(
        director, "roll-1", "parked", ask,
        "--watch-scratch", watch, "--log", log, "--ask-n", "1",
        env=env,
    )


def hasher_env(tmp_path: Path, body: str) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "sha256sum"
    exe.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    exe.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    return env


def test_none_checkin_appends_one_line(tmp_path: Path) -> None:
    director, _, _ = seat_dirs(tmp_path)
    done = run(director, "roll-1", "row 3 building", "none")
    assert done.returncode == 0, done.stderr
    got = lines(director)
    assert len(got) == 1, got
    parts = got[0].split(" | ")
    assert parts[1:] == ["roll-1", "row 3 building", "ask: none"], got
    assert parts[0], got


def test_blocking_ask_without_ask_file_is_refused_by_name(tmp_path: Path) -> None:
    director, watch, log = seat_dirs(tmp_path)
    log.write_text("2026-10-19T10:00:00 SendMessage ask-1.md sha256=abc\n", encoding="utf-8")
    done = blocking(director, watch, log, "need a decision")
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr.strip() == "checkin: refused: ask_file_missing", done.stderr
    assert lines(director) == []


def test_blocking_ask_without_sendmessage_record_is_refused_by_name(tmp_path: Path) -> None:
    director, watch, log = seat_dirs(tmp_path)
    (watch / "ask-1.md").write_text("need a decision\n", encoding="utf-8")
    (watch / "ask-2.md").write_text("other\n", encoding="utf-8")
    record_send(log, watch, 2)
    log.write_text(log.read_text(encoding="utf-8") + "unrelated\n", encoding="utf-8")
    done = blocking(director, watch, log, "need a decision")
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr.strip() == "checkin: refused: sendmessage_not_recorded", done.stderr
    assert lines(director) == []


def test_blocking_ask_without_proof_arguments_is_refused(tmp_path: Path) -> None:
    director, _, _ = seat_dirs(tmp_path)
    done = run(director, "roll-1", "parked", "need a decision")
    assert done.returncode == 1
    assert done.stderr.strip() == "checkin: refused: ask_args_missing", done.stderr
    assert lines(director) == []


def test_blocking_ask_with_file_and_record_is_written(tmp_path: Path) -> None:
    director, watch, log = seat_dirs(tmp_path)
    (watch / "ask-1.md").write_text("Please:\nneed a decision\nsecond line\n", encoding="utf-8")
    record_send(log, watch)
    done = blocking(director, watch, log, "need a decision\nsecond line")
    assert done.returncode == 0, done.stderr
    got = lines(director)
    assert len(got) == 1 and got[0].endswith(" | ask: need a decision second line"), got


def test_old_send_record_cannot_vouch_for_a_different_question(tmp_path: Path) -> None:
    director, watch, log = seat_dirs(tmp_path)
    (watch / "ask-1.md").write_text("old question already sent\n", encoding="utf-8")
    record_send(log, watch)
    done = blocking(director, watch, log, "different hidden question")
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr.strip() == "checkin: refused: ask_text_not_in_file", done.stderr
    assert lines(director) == []


def test_ask_file_changed_after_send_is_refused(tmp_path: Path) -> None:
    director, watch, log = seat_dirs(tmp_path)
    (watch / "ask-1.md").write_text("old question already sent\n", encoding="utf-8")
    record_send(log, watch)
    with (watch / "ask-1.md").open("a", encoding="utf-8") as fh:
        fh.write("and a different hidden question\n")
    done = blocking(director, watch, log, "different hidden question")
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr.strip() == "checkin: refused: ask_digest_mismatch", done.stderr
    assert lines(director) == []


def test_tick_finds_planted_ask_and_ignores_none(tmp_path: Path) -> None:
    director, _, _ = seat_dirs(tmp_path)
    (director / "checkins.md").write_text(
        "t1 | roll-1 | building | ask: none\n"
        "t2 | roll-1 | parked on row 9 | ask: which base should row 9 use?\n"
        "t3 | chart-1 | reading | ask: none\n",
        encoding="utf-8",
    )
    done = run("--tick", director)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        "ASK roll-1: which base should row 9 use?",
        "CURSOR 3",
    ], done.stdout


def test_tick_without_ack_prints_the_same_ask_again(tmp_path: Path) -> None:
    director, _, _ = seat_dirs(tmp_path)
    (director / "checkins.md").write_text(
        "t1 | roll-1 | parked | ask: choose the base\n", encoding="utf-8"
    )
    first = run("--tick", director).stdout.splitlines()
    second = run("--tick", director).stdout.splitlines()
    assert first == ["ASK roll-1: choose the base", "CURSOR 1"], first
    assert second == first, second


def test_ack_advances_the_cursor_and_later_ticks_see_only_new_lines(tmp_path: Path) -> None:
    director, _, _ = seat_dirs(tmp_path)
    path = director / "checkins.md"
    path.write_text("t1 | roll-1 | s | ask: first question\n", encoding="utf-8")
    assert run("--tick", director).stdout.splitlines() == ["ASK roll-1: first question", "CURSOR 1"]
    assert run("--ack", director, 1).returncode == 0
    assert run("--tick", director).stdout == ""
    with path.open("a", encoding="utf-8") as fh:
        fh.write("t2 | roll-1 | s | ask: none\n")
        fh.write("free text with no fields\n")
        fh.write("t4 | chart-1 | s | ask: second question | with a bar\n")
    out = run("--tick", director).stdout.splitlines()
    assert out == [
        "UNPARSED: free text with no fields",
        "ASK chart-1: second question | with a bar",
        "CURSOR 4",
    ], out


def test_ack_refuses_a_cursor_beyond_the_file_or_non_numeric(tmp_path: Path) -> None:
    director, _, _ = seat_dirs(tmp_path)
    (director / "checkins.md").write_text("t1 | roll-1 | s | ask: none\n", encoding="utf-8")
    for bad in ("2", "x"):
        done = run("--ack", director, bad)
        assert done.returncode == 1, done.stdout + done.stderr
        assert done.stderr.strip() == "checkin: refused: ack_cursor_invalid", done.stderr
    assert not (director / "checkins-seen").exists()


def test_tick_without_checkins_file_is_quiet(tmp_path: Path) -> None:
    director, _, _ = seat_dirs(tmp_path)
    done = run("--tick", director)
    assert done.returncode == 0 and done.stdout == ""


def test_hasher_exit_without_output_refuses_ask_digest_unavailable(tmp_path: Path) -> None:
    director, watch, log = seat_dirs(tmp_path)
    (watch / "ask-1.md").write_text("need a decision\n", encoding="utf-8")
    log.write_text(
        "2026-10-19T10:00:00 SendMessage ask-1.md sha256=\n", encoding="utf-8"
    )
    env = hasher_env(tmp_path, "exit 1\n")
    done = blocking(director, watch, log, "need a decision", env=env)
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr.strip() == "checkin: refused: ask_digest_unavailable", done.stderr
    assert lines(director) == []


def test_regex_active_digest_refuses_ask_digest_unavailable(tmp_path: Path) -> None:
    director, watch, log = seat_dirs(tmp_path)
    (watch / "ask-1.md").write_text("need a decision\n", encoding="utf-8")
    log.write_text(
        "2026-10-19T10:00:00 SendMessage ask-1.md sha256=anything\n",
        encoding="utf-8",
    )
    env = hasher_env(tmp_path, "echo '.* ask-1.md'\n")
    done = blocking(director, watch, log, "need a decision", env=env)
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr.strip() == "checkin: refused: ask_digest_unavailable", done.stderr
    assert lines(director) == []


def test_short_hex_digest_refuses_ask_digest_unavailable(tmp_path: Path) -> None:
    director, watch, log = seat_dirs(tmp_path)
    (watch / "ask-1.md").write_text("need a decision\n", encoding="utf-8")
    short = "a" * 63
    log.write_text(
        f"2026-10-19T10:00:00 SendMessage ask-1.md sha256={short}\n",
        encoding="utf-8",
    )
    env = hasher_env(tmp_path, f"echo {short}\n")
    done = blocking(director, watch, log, "need a decision", env=env)
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr.strip() == "checkin: refused: ask_digest_unavailable", done.stderr
    assert lines(director) == []


def test_hasher_exit_with_valid_hex_refuses_ask_digest_unavailable(tmp_path: Path) -> None:
    director, watch, log = seat_dirs(tmp_path)
    (watch / "ask-1.md").write_text("need a decision\n", encoding="utf-8")
    hex64 = "a" * 64
    log.write_text(
        f"2026-10-19T10:00:00 SendMessage ask-1.md sha256={hex64}\n",
        encoding="utf-8",
    )
    env = hasher_env(tmp_path, f"echo {hex64}\nexit 1\n")
    done = blocking(director, watch, log, "need a decision", env=env)
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr.strip() == "checkin: refused: ask_digest_unavailable", done.stderr
    assert lines(director) == []
