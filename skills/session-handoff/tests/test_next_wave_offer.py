"""The close's next-wave offer: the four thresholds, the line, the CLI on explicit counts."""
from decimal import Decimal
from pathlib import Path
import subprocess
import sys

import pytest

import meter_board as mb
import next_wave_offer as nwo

MODULE = Path(nwo.__file__)

NORMAL = (
    "Posture (meter board): NORMAL — Claude 5h binding window has 80.0% quota share "
    "remaining >= 50.0% window share remaining."
)
LEAN = (
    "Posture (meter board): LEAN — Claude 5h binding window has 10.0% quota share "
    "remaining < 50.0% window share remaining."
)
UNAVAILABLE = (
    "Posture (meter board): UNAVAILABLE — primary Claude pool binding window "
    "unavailable: expected 5h and 7d meter data."
)
TIGHT = (
    "TIGHT-RUNWAY HEADS-UP: Claude 5h 10.0% quota remaining < 50.0% window remaining. "
    "Notification only; work continues."
)
# meter_board emits no EXHAUSTED string today; this is the marker SP5 names.
EXHAUSTED = "Runway: Codex 5h EXHAUSTED — 0.0% quota remaining; non-blocking."

TAIL = "Next wave: the queue is in its tail (0 ready, 1 build outstanding, 8 latent AI-able items, pools NORMAL); a CHART seat can chart the next wave."


def tail(**override):
    args = {"ready_rows": 0, "builds_outstanding": 1, "latent_ai_able": 8, "pool_lines": [NORMAL]}
    args.update(override)
    return nwo.offer_line(**args)


def meter_lines(five_hour_quota, seven_day_quota):
    """meter_board's own output lines for two Claude windows (window share 50%)."""
    assessments = [
        mb.PoolAssessment(label, "tight" if quota < Decimal("0.5") else "healthy",
                          quota, Decimal("0.5"))
        for label, quota in (("5h", five_hour_quota), ("7d", seven_day_quota))
    ]
    runway, _ = mb.render_runway_assessment(assessments)
    return [*runway, mb.render_posture_assessment(assessments)]


# ------------------------------------------------------------ the thresholds


def test_a_queue_in_its_tail_prints_exactly_one_line():
    line = tail()
    assert line == TAIL
    assert "\n" not in line


@pytest.mark.parametrize(
    "violated",
    [
        {"ready_rows": 1},
        {"builds_outstanding": 2},
        {"latent_ai_able": 5},
        {"pool_lines": [NORMAL, TIGHT]},
        {"pool_lines": [NORMAL, EXHAUSTED]},
    ],
    ids=["ready", "outstanding", "latent", "tight", "exhausted"],
)
def test_each_threshold_violated_on_its_own_prints_nothing(violated):
    assert tail(**violated) is None


@pytest.mark.parametrize(
    "edge,expected",
    [
        ({"builds_outstanding": 0}, "0 builds outstanding"),
        ({"builds_outstanding": 1}, "1 build outstanding"),
        ({"latent_ai_able": 6}, "6 latent AI-able items"),
        ({"pool_lines": [LEAN]}, "pools LEAN"),
        ({"pool_lines": [UNAVAILABLE]}, "pools UNAVAILABLE"),
        ({"pool_lines": []}, "pools not read"),
    ],
)
def test_the_thresholds_sit_exactly_on_their_boundaries(edge, expected):
    assert expected in tail(**edge)


def test_an_uncounted_latent_supply_still_offers_and_says_so():
    line = tail(latent_ai_able=None)
    assert "latent AI-able supply not counted" in line
    assert "not counted" in line
    assert tail(latent_ai_able=None, ready_rows=1) is None
    assert tail(latent_ai_able=None, builds_outstanding=2) is None
    assert tail(latent_ai_able=None, pool_lines=[TIGHT]) is None


@pytest.mark.parametrize("bad", [-1, True, 1.0, "0"])
def test_a_malformed_count_is_refused_not_guessed(bad):
    with pytest.raises(ValueError):
        tail(ready_rows=bad)


# ------------------------------------------------- reading meter_board output


def test_the_pool_state_is_read_from_meter_boards_own_lines():
    assert nwo.pool_state(meter_lines(Decimal("0.8"), Decimal("0.9"))) == "NORMAL"
    lean = meter_lines(Decimal("0.8"), Decimal("0.1"))
    assert any(line.startswith("TIGHT-RUNWAY HEADS-UP") for line in lean)
    assert nwo.pool_state(lean) == "TIGHT"
    assert tail(pool_lines=meter_lines(Decimal("0.8"), Decimal("0.9"))) == TAIL
    assert tail(pool_lines=lean) is None


def test_exhausted_outranks_tight_which_outranks_the_posture():
    assert nwo.pool_state([NORMAL, TIGHT, EXHAUSTED]) == "EXHAUSTED"
    assert nwo.pool_state([NORMAL, TIGHT]) == "TIGHT"
    assert nwo.pool_state([LEAN]) == "LEAN"
    assert nwo.pool_state(UNAVAILABLE) == "UNAVAILABLE"
    assert nwo.pool_state("") == "not read"


# ----------------------------------------------------------------------- CLI


def run_cli(*args):
    return subprocess.run([sys.executable, str(MODULE), *args], capture_output=True, text=True)


def test_cli_prints_the_line_once_and_exits_zero(tmp_path):
    meter = tmp_path / "meter.txt"
    meter.write_text(NORMAL + "\n")
    done = run_cli("--ready", "0", "--outstanding", "1", "--latent", "8", "--meter-file", str(meter))
    assert done.returncode == 0
    assert done.stdout == TAIL + "\n"


def test_cli_prints_nothing_and_exits_zero_when_a_threshold_fails(tmp_path):
    meter = tmp_path / "meter.txt"
    meter.write_text(NORMAL + "\n" + TIGHT + "\n")
    for args in (
        ("--ready", "1", "--outstanding", "0", "--latent", "9"),
        ("--ready", "0", "--outstanding", "2", "--latent", "9"),
        ("--ready", "0", "--outstanding", "1", "--latent", "5"),
        ("--ready", "0", "--outstanding", "1", "--latent", "9", "--meter-file", str(meter)),
    ):
        done = run_cli(*args)
        assert (done.returncode, done.stdout) == (0, ""), args


def test_cli_without_a_latent_count_says_it_was_not_counted():
    done = run_cli("--ready", "0", "--outstanding", "0")
    assert done.returncode == 0
    assert "not counted" in done.stdout
    assert done.stdout.count("\n") == 1


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("--ready", "0"),
        ("--ready", "-1", "--outstanding", "0"),
        ("--sot", "x.md", "--ready", "0", "--outstanding", "0"),
    ],
)
def test_cli_refuses_a_malformed_invocation(args):
    done = run_cli(*args)
    assert done.returncode == 2
    assert done.stdout == ""


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("--outstanding", "0"),
        ("--ready", "0"),
        ("--ready", "0", "--latent", "9"),
        ("--outstanding", "0", "--latent", "9"),
    ],
)
def test_cli_without_both_counts_exits_two_with_one_stderr_line_and_no_offer(args):
    done = run_cli(*args)
    assert done.returncode == 2
    assert done.stdout == ""
    assert done.stderr.startswith("next_wave_offer:")
    assert done.stderr.count("\n") == 1


def test_cli_names_an_unreadable_file_and_exits_two(tmp_path):
    done = run_cli("--ready", "0", "--outstanding", "0", "--meter-file", str(tmp_path / "absent.txt"))
    assert done.returncode == 2
    assert done.stdout == ""
    assert done.stderr.startswith("next_wave_offer:")
