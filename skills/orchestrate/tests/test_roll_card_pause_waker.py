"""A paused seat resumes within a minute of its pool's reset, using the ROLL card's own waker line.

The stub seat follows the card's pool-pause rule literally on the board `meter_board.py`
renders (`render_meter_board`, the formatter the CLI prints through): the Claude meter's
`(resets <ISO>)`, or an OMP pool's `resets in <D>` plus the header's `as of <ISO>`. It sets
`<S>` to the seconds from now to that time plus 5, runs the card's `PAUSE_WAKER_COMMAND:`
line in the background, and resumes when its wake line arrives. Because both the reset
clauses and the command are read from the card, removing or breaking either turns this
test RED.

Override the card under test with ROLL_CARD_PAUSE_WAKER_CARD (a scratch copy, for mutation runs).
"""

from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ROLL_CARD = ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "roll.md"
DIRECTOR_CARD = ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "director.md"
sys.path.insert(0, str(ROOT / "scripts" / "lanes"))

import anthropic_usage  # noqa: E402
import meter_board  # noqa: E402

WAKER_RE = re.compile(r"^PAUSE_WAKER_COMMAND: (.+)$", re.MULTILINE)
ABSOLUTE_RE = re.compile(r"\(resets (\S+)\)")
RELATIVE_RE = re.compile(r"resets in ((?:\d+[dhms])+)")
AS_OF_RE = re.compile(r"as of (\S+?)\):")
UNIT_S = {"d": 86400, "h": 3600, "m": 60, "s": 1}
OMP_FIXTURE = ROOT / "scripts" / "lanes" / "tests" / "fixtures" / "omp_usage_sample_2026-09-28.txt"
ABSOLUTE_CLAUSE = "the Claude meter's `(resets <ISO>)`"
RELATIVE_CLAUSE = "an OMP pool's `resets in <D>` plus the header's `as of <ISO>`"
RESET_OFFSET_S = 5
MARGIN_S = 5
RESUME_WINDOW_S = 60


def _card_text() -> str:
    raw = os.environ.get("ROLL_CARD_PAUSE_WAKER_CARD")
    return (Path(raw) if raw else ROLL_CARD).read_text(encoding="utf-8")


def _waker_template() -> str:
    found = WAKER_RE.findall(_card_text())
    assert len(found) == 1, f"the ROLL card must carry exactly one PAUSE_WAKER_COMMAND: line, found {len(found)}"
    return found[0]


def _claude_board(reset: datetime, omp_usage_text: str | None = None, as_of: str | None = None) -> str:
    """The board `meter_board.py` prints, with a real Claude-meter reading (5h window ending at `reset`)."""
    reading = anthropic_usage.UsageReading(
        status="ok",
        checked_at="2026-10-22T10:00:00Z",
        raw={"five_hour": {"utilization": 0, "resets_at": reset.isoformat()}},
    )
    return meter_board.render_meter_board(reading, omp_usage_text=omp_usage_text, omp_usage_as_of=as_of)


def _seat_reset_time(board: str, pool_line: str) -> datetime | None:
    """The reset time the card's rule yields for the board line holding `pool_line`, or None.

    A form counts only while the card text carries its clause, so removing a clause turns the
    seat's result into None.
    """
    card = _card_text()
    line = next((ln for ln in board.splitlines() if pool_line in ln), None)
    assert line, f"no {pool_line!r} line on the board:\n{board}"
    relative = RELATIVE_RE.search(line)
    if relative and RELATIVE_CLAUSE in card:
        header = AS_OF_RE.search(board)
        assert header, f"no `as of <ISO>` header on the board:\n{board}"
        offset = sum(int(n) * UNIT_S[u] for n, u in re.findall(r"(\d+)([dhms])", relative.group(1)))
        return datetime.fromisoformat(header.group(1).replace("Z", "+00:00")) + timedelta(seconds=offset)
    absolute = ABSOLUTE_RE.search(line)
    if absolute and ABSOLUTE_CLAUSE in card:
        return datetime.fromisoformat(absolute.group(1))
    return None


def _stub_seat_pauses_until_reset() -> tuple[datetime, datetime]:
    """Pause the stub seat on a Claude-meter pool whose reset is 5 s out; return (reset, resumed-at)."""
    reset = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=RESET_OFFSET_S)
    resets_at = _seat_reset_time(_claude_board(reset), "5h:")
    assert resets_at, "the card's rule yields no reset time from the Claude meter's (resets <ISO>) form"

    seconds = math.ceil((resets_at - datetime.now(timezone.utc)).total_seconds()) + MARGIN_S
    command = (
        _waker_template()
        .replace("<S>", str(seconds))
        .replace("<seat>", "stub-seat")
        .replace("<pool>", "claude 5h")
    )
    assert "<" not in command, f"card waker line has an unfilled placeholder: {command}"

    waker = subprocess.Popen(
        ["bash", "-c", command], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        out, err = waker.communicate(timeout=seconds + RESUME_WINDOW_S)
    except subprocess.TimeoutExpired:
        waker.kill()
        waker.communicate()
        raise AssertionError("stub seat never resumed: the waker produced no wake line in time")
    resumed = datetime.now(timezone.utc)
    assert waker.returncode == 0, f"waker failed ({waker.returncode}): {err}"
    assert out.strip().startswith("WAKE"), f"waker printed no wake line: {out!r}"
    assert "resume the dispatch loop" in out, f"wake line does not resume the dispatch loop: {out!r}"
    return resets_at, resumed


def test_paused_seat_resumes_within_a_minute_of_reset() -> None:
    resets_at, resumed = _stub_seat_pauses_until_reset()
    lag = (resumed - resets_at).total_seconds()
    assert lag >= 0, f"waker fired {-lag:.1f}s before the reset, so the fresh window was not yet open"
    assert lag <= RESUME_WINDOW_S, f"waker fired {lag:.1f}s after the reset, past the {RESUME_WINDOW_S}s bound"


def test_card_names_waker_checkin_and_the_single_sleep_exception() -> None:
    card = _card_text()
    assert "Pool pause is the one exception to that ban" in card
    assert "paused: waker resumes <resets_at + 5s, ISO>" in card
    assert "A pause with no waker is a stall." in card


def test_director_tick_nudges_a_paused_seat_past_its_resume_time() -> None:
    tick = DIRECTOR_CARD.read_text(encoding="utf-8")
    assert "`paused: waker resumes <ISO>`" in tick
    assert "past it with no later check-in" in tick
    assert "a pause check-in with no such time" in tick


def test_card_rule_reads_the_claude_meters_absolute_reset() -> None:
    reset = datetime(2026, 10, 22, 15, 0, 0, tzinfo=timezone.utc)
    got = _seat_reset_time(_claude_board(reset), "5h:")
    assert got == reset, f"Claude meter (resets <ISO>) gave {got}, wanted {reset}"


def test_card_rule_reads_an_omp_pools_relative_reset_against_the_board_header() -> None:
    as_of = "2026-10-22T10:00:00Z"
    reset = datetime(2026, 10, 22, 10, 0, 0, tzinfo=timezone.utc)
    board = _claude_board(reset, OMP_FIXTURE.read_text(encoding="utf-8"), as_of)
    assert f"(pasted verbatim, as of {as_of}):" in board, f"board header changed:\n{board}"
    got = _seat_reset_time(board, "Gemini (5 Hour)")
    wanted = datetime(2026, 10, 22, 14, 59, 0, tzinfo=timezone.utc)
    assert got == wanted, f"OMP `resets in 4h59m` under `as of {as_of}` gave {got}, wanted {wanted}"


def test_card_says_what_to_do_when_a_pool_shows_neither_reset_form() -> None:
    card = _card_text()
    assert "`paused: no reset time`" in card
    assert "never a guessed sleep" in card
