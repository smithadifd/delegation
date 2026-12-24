"""Tests for packet_final_target.py: a packet final reaches the chain's live seat.

A seat sends `packet final` to the successor it launched. If that successor
has already rolled, the message must go to the seat at the end of the
recorded successor chain, and an ambiguous chain must refuse and name the
candidate seats instead of guessing. Every fixture is a scratch ledger pair
written under tmp_path in the launcher's own column layout.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from skills.orchestrate import packet_final_target as pft

ROOT = Path(__file__).resolve().parents[3]
HELPER = ROOT / "skills" / "orchestrate" / "packet_final_target.py"
ROLL_CARD = ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "roll.md"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _seat_card import corpus_from  # noqa: E402
PACKET_TEMPLATE = ROOT / "skills" / "orchestrate" / "references" / "handoff-packet-template.md"

TS = "2026-10-12T12:00:00Z"


class Wave:
    """A wave scratch with launch-ledger.tsv and seat-lifecycle.tsv."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.ledger: list[str] = []
        self.lifecycle: list[str] = []
        self._next = 100

    def launch(self, label: str, *, after: str | None = None, brief: str | None = None,
               statuses: tuple[str, ...] = ("launched",), lifecycle_row: bool = True,
               watch: bool = True) -> Path:
        """Record a seat launch; `after` makes it a continuation of that seat's packet."""
        self._next += 1
        pid = str(self._next)
        ws = f"workspace:{self._next}"
        cwd = str(self.root / label)
        kind = "ROLL" if after is None and brief is None else "continuation"
        if brief is None:
            brief = str(self.root / (f"handoff-{after}.txt" if after else f"brief-{label}.md"))
        for status in statuses:
            self.ledger.append("\t".join([
                TS, kind, "claude", "claude-opus-5-5", "medium", cwd, brief,
                ws, pid, status, "-", "300000",
            ]))
        if lifecycle_row:
            self.lifecycle.append("\t".join([
                TS, "launch", label, "claude", cwd, ws, "-", pid, "workspace",
                "-", "-", "-", "-",
            ]))
        watch_dir = self.root / f"watch-{label}"
        watch_dir.mkdir(exist_ok=True)
        if watch and lifecycle_row:
            self.lifecycle.append("\t".join([
                TS, "watch", label, "claude", cwd, "-",
                "2d058968-8579-4fcb-a518-d22bc9329901", "999", str(watch_dir),
                "-", "-", "16777233", "242989602",
            ]))
        return watch_dir

    def ack(self, predecessor: str, successor: str) -> None:
        self.lifecycle.append("\t".join([
            TS, "ack", predecessor, "-", "-", "-", "-", "-", "-", "-", successor, "-", "-",
        ]))

    def write(self) -> Path:
        (self.root / "launch-ledger.tsv").write_text("\n".join(self.ledger) + "\n", encoding="utf-8")
        (self.root / "seat-lifecycle.tsv").write_text("\n".join(self.lifecycle) + "\n", encoding="utf-8")
        return self.root


def three_seat_chain(tmp_path: Path) -> Wave:
    """A -> B -> C: A launched B from its packet, then B rolled and launched C."""
    wave = Wave(tmp_path)
    wave.launch("A")
    wave.launch("B", after="A")
    # The live ledger records a second outcome row for the same launch; it
    # is still one seat, not a second successor.
    wave.launch("C", after="B", statuses=("launched", "watch_unarmed_unverified"))
    return wave


def run(scratch: Path, seat: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = pft.main(["--scratch", str(scratch), "--seat", seat])
    out, err = capsys.readouterr()
    return code, out, err


# --- the forward walk -------------------------------------------------------


def test_packet_final_to_a_rolled_successor_reaches_the_tail(tmp_path, capsys):
    scratch = three_seat_chain(tmp_path).write()
    assert run(scratch, "B", capsys) == (0, "C\n", "")


def test_a_ledger_holding_a_quit_sent_row_is_not_malformed(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    # The retire path appends this row right after it typed /quit into B.
    wave.lifecycle.append("\t".join([TS, "quit-sent", "B", *["-"] * 10]))
    assert run(wave.write(), "B", capsys) == (0, "C\n", "")


def test_packet_final_reads_quit_refused(tmp_path, capsys):
    # A retire that refused after /quit appends this launcher-shaped row
    # (timestamp, event, label, refusal token, nine dashes). It must not change
    # which seat resolves as the live tail.
    (tmp_path / "plain").mkdir()
    (tmp_path / "refused").mkdir()
    plain = three_seat_chain(tmp_path / "plain")
    plain.ack("B", "C")
    plain.lifecycle.append("\t".join([TS, "quit-sent", "B", *["-"] * 10]))
    expected = run(plain.write(), "B", capsys)
    assert expected == (0, "C\n", "")

    refused = three_seat_chain(tmp_path / "refused")
    refused.ack("B", "C")
    refused.lifecycle.append("\t".join([TS, "quit-sent", "B", *["-"] * 10]))
    refused.lifecycle.append(
        "\t".join([TS, "quit-refused", "B", "launch_seat_retire_stop_timeout", *["-"] * 9])
    )
    assert run(refused.write(), "B", capsys) == expected


def test_packet_final_to_the_tail_stays_on_the_tail(tmp_path, capsys):
    scratch = three_seat_chain(tmp_path).write()
    assert run(scratch, "C", capsys) == (0, "C\n", "")


def test_walk_from_the_head_of_the_chain_reaches_the_tail(tmp_path, capsys):
    scratch = three_seat_chain(tmp_path).write()
    assert run(scratch, "A", capsys) == (0, "C\n", "")


def test_a_successor_launch_that_failed_is_not_a_second_successor(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    wave.launch("C2", after="B", statuses=("launched", "transcript_missing"))
    assert run(wave.write(), "B", capsys) == (0, "C\n", "")


def test_a_successor_launch_that_never_started_does_not_break_the_chain(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    # The launcher records `not_ready` with pid `-` and writes no seat row.
    wave.ledger.append("\t".join([
        TS, "continuation", "claude", "claude-opus-5-5", "medium", str(tmp_path / "D"),
        str(tmp_path / "handoff-C.txt"), "workspace:999", "-", "not_ready", "-", "300000",
    ]))
    assert run(wave.write(), "B", capsys) == (0, "C\n", "")


def test_a_seat_whose_launch_failed_cannot_be_addressed(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    wave.launch("C2", after="B", statuses=("launched", "launch_refused"))
    code, out, err = run(wave.write(), "C2", capsys)
    assert (code, out) == (1, "")
    assert err.startswith("packet_final_target_unknown_seat: 'C2'"), err
    assert "(candidate seats: A, B, C)" in err, err


def test_cli_prints_only_the_tail_label(tmp_path):
    scratch = three_seat_chain(tmp_path).write()
    result = subprocess.run(
        [sys.executable, str(HELPER), "--scratch", str(scratch), "--seat", "B"],
        capture_output=True, text=True, check=False,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "C\n", "")


# --- refusals ---------------------------------------------------------------


def test_fork_refuses_and_names_both_successors(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    wave.launch("D", after="B")
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (1, "")
    assert err.startswith("packet_final_target_fork: B has 2 recorded successors"), err
    assert "(candidate seats: C, D)" in err, err


def test_cycle_refuses_and_names_the_loop(tmp_path, capsys):
    wave = Wave(tmp_path)
    wave.launch("A", after="C")
    wave.launch("B", after="A")
    wave.launch("C", after="B")
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (1, "")
    assert err.startswith("packet_final_target_cycle: the successor chain loops: B -> C -> A -> B"), err
    assert "(candidate seats: B, C, A)" in err, err


def test_unknown_seat_refuses_and_lists_recorded_seats(tmp_path, capsys):
    scratch = three_seat_chain(tmp_path).write()
    code, out, err = run(scratch, "Z", capsys)
    assert (code, out) == (1, "")
    assert err.startswith("packet_final_target_unknown_seat: 'Z' has no launch row"), err
    assert "(candidate seats: A, B, C)" in err, err


def test_unknown_seat_is_never_fuzzy_matched(tmp_path, capsys):
    scratch = three_seat_chain(tmp_path).write()
    code, _, err = run(scratch, "b", capsys)
    assert code == 1
    assert err.startswith("packet_final_target_unknown_seat: 'b'"), err


def test_broken_link_refuses_when_the_successor_has_no_seat_row(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    wave.launch("X", after="C", lifecycle_row=False)
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (1, "")
    assert err.startswith(
        "packet_final_target_broken_link: C has a recorded successor missing from the ledger"
    ), err
    assert "(candidate seats: B, C)" in err, err


def test_successor_label_launched_twice_refuses(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    wave.launch("C", after="B")
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (1, "")
    assert err.startswith("packet_final_target_seat_reused: C has 2 launch rows"), err
    assert "(candidate seats: C)" in err, err


def test_addressed_label_launched_twice_refuses(tmp_path, capsys):
    wave = Wave(tmp_path)
    wave.launch("A")
    wave.launch("A")
    code, out, err = run(wave.write(), "A", capsys)
    assert (code, out) == (1, "")
    assert err.startswith("packet_final_target_seat_reused: A has 2 launch rows"), err


@pytest.mark.parametrize("receipt", ["done.txt", "retired-C.txt"])
def test_tail_that_finished_or_retired_refuses(tmp_path, capsys, receipt):
    wave = three_seat_chain(tmp_path)
    (tmp_path / "watch-C" / receipt).write_text("x\n", encoding="utf-8")
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (1, "")
    assert err.startswith(f"packet_final_target_tail_retired: C has {tmp_path / 'watch-C' / receipt}"), err


def test_tail_that_already_handed_off_refuses(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    wave.ack("C", "E")
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (1, "")
    assert err.startswith("packet_final_target_tail_handed_off: C already handed off to E"), err


def test_seat_launch_without_a_launch_ledger_row_refuses(tmp_path, capsys):
    wave = Wave(tmp_path)
    wave.launch("B")
    wave.ledger = []
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (1, "")
    assert err.startswith(
        "packet_final_target_unjoined_seat: B has a seat-lifecycle launch row "
        "but no launched launch-ledger row"
    ), err
    assert "(candidate seats: B)" in err, err


def test_a_brief_from_another_wave_is_not_a_link(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    other = tmp_path / "other-wave"
    other.mkdir()
    wave.launch("X", brief=str(other / "handoff-C.txt"))
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (1, "")
    assert err.startswith(
        f"packet_final_target_foreign_brief: a launch continues C from a packet "
        f"outside this scratch: {other / 'handoff-C.txt'}"
    ), err
    assert "X" not in err.split("(candidate seats:")[1], err


def test_a_failed_launch_from_another_wave_brief_does_not_block_the_tail(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    other = tmp_path / "other-wave"
    other.mkdir()
    wave.launch("X", brief=str(other / "handoff-C.txt"), statuses=("launched", "transcript_missing"))
    assert run(wave.write(), "B", capsys) == (0, "C\n", "")


def test_a_started_launch_from_another_wave_brief_still_refuses(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    other = tmp_path / "other-wave"
    other.mkdir()
    wave.launch("X", brief=str(other / "handoff-C.txt"), statuses=("launched", "watch_unarmed_unverified"))
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (1, "")
    assert err.startswith("packet_final_target_foreign_brief: a launch continues C"), err


def test_a_seat_whose_only_ledger_row_never_reached_launched_refuses(tmp_path, capsys):
    # `watch_unarmed_seat_live` is written when a launch exits before its
    # `launched` row; it is not a failed status, so the seat is recorded but
    # never joined. (A `launch_refused`-only seat is dropped as failed and
    # refuses as unknown_seat instead; see the failed-launch test above.)
    wave = Wave(tmp_path)
    wave.launch("B", statuses=("watch_unarmed_seat_live",))
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (1, "")
    assert err.startswith("packet_final_target_unjoined_seat: B has a seat-lifecycle launch row"), err


def test_a_brief_from_another_wave_naming_no_seat_here_is_ignored(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    other = tmp_path / "other-wave"
    other.mkdir()
    wave.launch("X", brief=str(other / "handoff-Q.txt"))
    assert run(wave.write(), "B", capsys) == (0, "C\n", "")


def test_a_same_scratch_brief_links_through_a_symlinked_scratch_path(tmp_path, capsys):
    real = tmp_path / "wave"
    real.mkdir()
    three_seat_chain(real).write()
    alias = tmp_path / "alias"
    alias.symlink_to(real)
    assert run(alias, "B", capsys) == (0, "C\n", "")


def test_acknowledgements_are_not_chain_links(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    # C accepted A's packet final directly; A still has exactly one launch successor.
    wave.ack("A", "C")
    assert run(wave.write(), "A", capsys) == (0, "C\n", "")


def test_malformed_ledger_cannot_be_verified(tmp_path, capsys):
    wave = three_seat_chain(tmp_path)
    wave.ledger.append("only\tthree\tcolumns")
    code, out, err = run(wave.write(), "B", capsys)
    assert (code, out) == (2, "")
    assert err.startswith("packet_final_target_ledger_malformed:"), err


def test_missing_ledger_cannot_be_verified(tmp_path, capsys):
    code, out, err = run(tmp_path, "B", capsys)
    assert (code, out) == (2, "")
    assert err.startswith("packet_final_target_ledger_unreadable:"), err


# --- the hand-off instruction -----------------------------------------------


def test_roll_card_resolves_the_packet_final_target_before_sending():
    text = " ".join(corpus_from(ROLL_CARD).split())
    assert "skills/orchestrate/packet_final_target.py --scratch" in text
    assert "send `packet final: <path>` once over `SendMessage` to the label it prints" in text
    assert "on a nonzero exit send it to nobody" in text


def test_roll_card_releases_only_the_named_packets_lanes():
    text = corpus_from(ROLL_CARD)
    rule = (
        "The § 3 lanes belong to <seat> until you receive "
        "\"packet final: <this packet's path>\" over SendMessage; start at the row "
        "named below and collect this packet's § 3 only after that."
    )
    # Once in the card's WRAP step (1) instruction, once in the packet template.
    assert text.count(rule) == 1, text.count(rule)
    assert PACKET_TEMPLATE.read_text(encoding="utf-8").count(rule) == 1
    flat = " ".join(text.split())
    assert (
        "A seat collects only the § 3 of the packet a `packet final` names; each "
        "packet's lanes stay with its writer until a `packet final` naming that "
        "packet arrives." in flat
    )
