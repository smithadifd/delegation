import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _seat_card import corpus_from  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
ROLL_CARD = Path(os.environ.get("ROLL_CARD_PATH", str(ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "roll.md")))
PACKET_TEMPLATE = ROOT / "skills" / "orchestrate" / "references" / "handoff-packet-template.md"


def _section(text: str, heading: str) -> str:
    match = re.search(
        rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.S | re.M
    )
    assert match, f"missing section {heading}"
    return match.group(1)


def test_packet_shape_section_pins_cap_and_paging_rule():
    body = _section(PACKET_TEMPLATE.read_text(encoding="utf-8"), "Packet shape (20 KB cap)")
    for clause in (
        "capped at 20 KB",
        "never reads the packet whole",
        "handoff-<seat>-part2.txt",
        "in § 0 before launch",
        "after every drain-time append",
        "Do not rewrite or move text already visible",
        "the one exception is filling a helper-added § 3 row's `<fill>` values in place before `--check`",
        "kickoff carries the packet's § 0",
        "Open elections inline",
        "DONE at § 4 and Open elections at § 6",
        "collects § 3 only after `packet final`",
        "never inlined or copied forward",
        "first two successors",
        "Subtract birth turns from dispatch turns",
    ):
        assert clause in body, f"missing packet rule: {clause}"
    assert body.count("`wc -c`") == 2, "missing packet rule: both size checks use wc -c"


def test_roll_card_cites_the_packet_shape_from_its_stop_rules():
    stop = _section(corpus_from(ROLL_CARD), "Stop rules")
    assert (
        "[handoff-packet-template.md](../handoff-packet-template.md) § Packet shape (20 KB cap)"
        in stop
    ), "the WRAP step must cite the packet template's cap"
    core_stop = _section(ROLL_CARD.read_text(encoding="utf-8"), "Stop rules")
    assert (
        "The core is read once, at birth; each JIT file is read at its trigger "
        "and never at birth." in core_stop
    )


def test_packet_shape_section_does_not_split_stop_rules():
    core_stop = _section(ROLL_CARD.read_text(encoding="utf-8"), "Stop rules")
    assert (
        "The unconditional form in [roll-wrap.md](roll-wrap.md) § Stop rules step (2) "
        "is deliberate" in core_stop
    ), "the core must cite roll-wrap.md for the unconditional ping form"
    assert "The unconditional form above" not in core_stop
    assert "read [roll-wrap.md](roll-wrap.md) § Stop rules in full" in core_stop
    retire = _section(
        (ROLL_CARD.parent / "roll-retire.md").read_text(encoding="utf-8"), "Retirement"
    )
    assert "The successor owns retirement" in retire

def test_packet_final_lists_every_open_roll_pr_and_diffs_section_3():
    text = corpus_from(ROLL_CARD)
    stop = _section(text, "Stop rules")
    assert "gh pr list --state open --search 'head:roll-'" in stop
    assert "diff it against the packet's § 3" in stop
    assert "added with its row id or flagged `UNOWNED`" in stop


def test_packet_final_command_names_repos_and_updates_then_checks():
    stop = _section(corpus_from(ROLL_CARD), "Stop rules")
    assert "--packet <path> --repo <owner/repo> --repo <owner/other-repo> --write" in stop
    assert "repeat `--repo` for every" in stop
    assert "same command with `--check` in place of `--write`" in stop
    assert "resolve a nonzero result before sending the packet" in stop
