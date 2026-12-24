"""The push escalation is stated where it is used, never by a dead pointer.

CS8 deleted the ROLL-open codex auth smoke from § 0, and with it the only text
that defined "auth-class" and named the push-notification tool. An instruction
never cites a section for a rule that section no longer holds, so the skill
text may not send a push back to § 0, and may not use "auth-class" unless the
same file defines it.
"""

from __future__ import annotations

import re
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "SKILL.md"

SECTION_ZERO = re.compile(r"§\s*0(?![0-9])")
PUSH = re.compile(r"push", re.IGNORECASE)
AUTH_CLASS = re.compile(r"auth[- ]class", re.IGNORECASE)
# A definition reads as a bolded term followed by a dash, the shape the
# deleted text used: **Auth-class failure** — read as exactly ...
AUTH_CLASS_DEFINITION = re.compile(r"\*\*auth-class[^*]*\*\*\s*[—-]", re.IGNORECASE)


def test_no_push_rule_points_at_section_zero() -> None:
    # Per line: a table row is one line, and a wrapped prose citation keeps
    # its section sign beside the word it qualifies.
    lines = SKILL.read_text(encoding="utf-8").splitlines()
    hits = [
        (n, line.strip()[:120])
        for n, line in enumerate(lines, 1)
        if SECTION_ZERO.search(line) and PUSH.search(line)
    ]
    assert hits == [], f"a push reference still cites § 0: {hits}"


def test_auth_class_is_never_used_undefined() -> None:
    text = SKILL.read_text(encoding="utf-8")
    uses = [m.start() for m in AUTH_CLASS.finditer(text)]
    if uses:
        assert AUTH_CLASS_DEFINITION.search(text), (
            f"'auth-class' is used {len(uses)} time(s) with no definition in "
            "skills/orchestrate/SKILL.md"
        )


def test_push_row_names_its_tool_and_trigger_in_place() -> None:
    text = SKILL.read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith("| **Push**")]
    assert len(rows) == 1, f"expected one Push row, found {len(rows)}"
    row = rows[0]
    assert "time-sensitive escalation:" in row, "the Push row must say what counts as time-sensitive"
    assert "`PushNotification`" in row, "the Push row must name the tool"
