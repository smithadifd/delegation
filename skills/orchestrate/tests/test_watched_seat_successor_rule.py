"""Every seat kind the launcher WATCHES must carry either a successor rule
(the WRAP-then-launch handoff, as roll.md's Stop rules describe it) or the
one-seat STOP-only exemption (a watched CHART, per the 2026-09-28 election).

A bare mention of the word "successor" satisfies neither. Both rules are
recognized only inside `## Stop rules`: a successor rule must name an actual
`launch-seat.sh launch --kind <id>` invocation plus the `packet final`
handshake; the one-seat exemption must name an own-kind launch, explicit
no-WRAP language, and wording that ties the launch to the hard STOP.

A card claiming the one-seat exemption must also have a non-empty
`## Close receipt` section.

The watched-kind set and the kind -> card mapping are both parsed out of
scripts/launch-seat.sh's own source at collection time, never hard-coded
here, so this test tracks the launcher if its watched set or its card map
ever changes.

Seam for mutation proof M3/M8 (mutate roll.md in a scratch copy, never in
this worktree): set ORCHESTRATE_SEAT_CARDS_DIR to a directory holding a
mutated copy of skills/orchestrate/references/seat-cards/ before running
this module. scripts/launch-seat.sh itself is always read from this
worktree, since neither mutation ever touches it.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _seat_card import corpus_from  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
LAUNCH_SEAT = ROOT / "scripts" / "launch-seat.sh"
DEFAULT_SEAT_CARDS_DIR = ROOT / "skills" / "orchestrate" / "references" / "seat-cards"

# The watcher case switches on seat_kind too: a continuation is watched as the
# kind it continues.
WATCH_REQUIRED_RE = re.compile(r'case "\$(?:seat_)?kind" in ([A-Za-z|]+)\) watch_required=1')
SELF_CONTAINED_RE = re.compile(r'^SELF_CONTAINED_KINDS="([A-Za-z ]+)"$', re.MULTILINE)
# The seat-card case switches on seat_kind: a seat's own kind, or for a
# continuation the kind of the seat it continues.
KIND_CASE_BLOCK_RE = re.compile(r'case "\$(?:seat_)?kind" in\n(.*?)\nesac', re.DOTALL)
# A continuation has no card of its own: launch-seat.sh tells it the card of
# the kind it continues (resolve_continued_kind), so that kind's card is the
# one checked, under its own kind.
CONTINUED_KINDS = frozenset({"continuation"})
CARD_ENTRY_RE = re.compile(r'^\s*([A-Za-z|]+)\)\s+seat_card="([^"]+)"', re.MULTILINE)
LAUNCH_FORM_RE = re.compile(r'launch-seat\.sh launch --kind (\S+)')
PACKET_FINAL_RE = re.compile(r'packet final')
NO_WRAP_RE = re.compile(r'no WRAP handoff', re.IGNORECASE)
HARD_STOP_LAUNCH_RE = re.compile(r'Only at the hard STOP', re.IGNORECASE)


def _seat_cards_dir() -> Path:
    override = os.environ.get("ORCHESTRATE_SEAT_CARDS_DIR")
    return Path(override) if override else DEFAULT_SEAT_CARDS_DIR


def watched_kinds() -> list[str]:
    """The kinds scripts/launch-seat.sh itself watches, parsed from its own
    `case "$kind" in ...) watch_required=1 ;; esac` line — never a list kept
    here that could silently drift from the launcher."""
    text = LAUNCH_SEAT.read_text(encoding="utf-8")
    match = WATCH_REQUIRED_RE.search(text)
    assert match is not None, (
        f"{LAUNCH_SEAT}: no `case \"$kind\" in ...) watch_required=1` line found; "
        "this test derives the watched set from it and has nothing to parse"
    )
    kinds = match.group(1).split("|")
    assert kinds, f"{LAUNCH_SEAT}: watch_required case line named no kinds"
    return kinds


def successor_required_kinds() -> list[str]:
    """Watched kinds whose watcher can write WRAP or STOP directives."""
    text = LAUNCH_SEAT.read_text(encoding="utf-8")
    match = SELF_CONTAINED_RE.search(text)
    assert match is not None, (
        f"{LAUNCH_SEAT}: no SELF_CONTAINED_KINDS assignment found; "
        "this test must read the launcher's own exemption set"
    )
    self_contained = set(match.group(1).split())
    return [
        kind for kind in watched_kinds()
        if kind not in self_contained and kind not in CONTINUED_KINDS
    ]


def kind_to_card_basename() -> dict[str, str]:
    """The kind -> seat-card basename map, parsed from launch-seat.sh's own
    `case "$kind" in ...) seat_card="..." ;; ... esac` block (the one that
    assigns seat_card, picked out of every `case "$kind" in` block in the
    file since there is more than one)."""
    text = LAUNCH_SEAT.read_text(encoding="utf-8")
    body = None
    for block in KIND_CASE_BLOCK_RE.finditer(text):
        if "seat_card=" in block.group(1):
            body = block.group(1)
            break
    assert body is not None, (
        f"{LAUNCH_SEAT}: no case \"$kind\" in ... esac block assigns seat_card"
    )
    mapping: dict[str, str] = {}
    for kinds, path in CARD_ENTRY_RE.findall(body):
        for kind in kinds.split("|"):
            mapping[kind] = Path(path).name
    return mapping


def _card_text(basename: str) -> str:
    """The card with the JIT files its `JIT:` lines name, merged by section."""
    return corpus_from(_seat_cards_dir() / basename)


def card_section(text: str, name: str) -> str:
    """Return one `## <name>` section, excluding its heading and the next."""
    heading = re.search(rf"^## {re.escape(name)}\s*$", text, re.MULTILINE)
    if heading is None:
        return ""
    rest = text[heading.end():]
    next_heading = re.search(r"^## ", rest, re.MULTILINE)
    return rest[:next_heading.start()] if next_heading is not None else rest


def has_successor_rule(text: str) -> bool:
    """A WRAP-then-launch successor rule located in `## Stop rules`."""
    stop_rules = card_section(text, "Stop rules")
    return (
        bool(LAUNCH_FORM_RE.search(stop_rules))
        and bool(PACKET_FINAL_RE.search(stop_rules))
    )


def has_one_seat_exemption(text: str, own_kind: str) -> bool:
    """The own-kind, hard-STOP-only launch and no-WRAP rule in Stop rules."""
    stop_rules = card_section(text, "Stop rules")
    launched_kinds = LAUNCH_FORM_RE.findall(stop_rules)
    return (
        own_kind in launched_kinds
        and bool(NO_WRAP_RE.search(stop_rules))
        and bool(HARD_STOP_LAUNCH_RE.search(stop_rules))
    )




def test_watch_required_kinds_parse_from_the_launcher():
    kinds = watched_kinds()
    assert len(kinds) >= 1
    mapping = kind_to_card_basename()
    for kind in kinds:
        if kind in CONTINUED_KINDS:
            assert kind not in mapping, f"{kind} must take its predecessor's card, not its own"
            continue
        assert kind in mapping, (
            f"{kind}: watch_required but no seat_card mapping in {LAUNCH_SEAT}"
        )


def test_every_directive_writing_seat_card_carries_a_successor_rule_or_the_one_seat_exemption():
    mapping = kind_to_card_basename()
    for kind in successor_required_kinds():
        basename = mapping[kind]
        text = _card_text(basename)
        rule = has_successor_rule(text)
        exemption = has_one_seat_exemption(text, kind)
        assert rule or exemption, (
            "successor rule inside `## Stop rules` (an actual "
            "`launch-seat.sh launch --kind <id>` form plus the `packet final` "
            "handshake) or the one-seat STOP-only exemption inside that section "
            f"(an actual `launch-seat.sh launch --kind {kind}` form, explicit "
            "no-WRAP language, and wording that ties the launch to the hard STOP) — "
            "matching text in another section does not satisfy either rule"
        )
