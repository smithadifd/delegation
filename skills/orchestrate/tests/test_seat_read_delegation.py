from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
REFERENCE = ROOT / "skills" / "orchestrate" / "references" / "seat-read-delegation.md"
CHART_KICKOFF = ROOT / "skills" / "chart-wave" / "references" / "16-step-6-kickoff.md"
HANDOFF = (
    ROOT / "skills" / "session-handoff" / "references" / "23-step-05-next-session-kickoff.md"
)  # step 5 lives in its own chapter since the 2026-09-21 split
SECOND_HARNESS = (
    ROOT / "skills" / "orchestrate" / "references" / "second-harness-seat-form.md"
)

CLAUSE_4 = (
    "the orchestrator does no source reads; builders/lint/reviews/reads are "
    "sub-agents or bare codex exec; pre-seat lint (CW12, reply-1); a STOP if "
    "the orchestrator passes 60% before its first build;"
)
ANNOTATION = (
    '(annotation: the clause\'s historical "CW12" is the final CW14 in Queue CW, E1)'
)
READ_BUDGET = (
    "READ-BUDGET before-first-build: <tokens or %> of window; "
    "STOP if >60% before the first build."
)
UNDER_1M_READ_BUDGET = f"Under-1M seats only: {READ_BUDGET}"


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    rest = text[start + len(heading) :]
    end = rest.find("\n### ")
    return rest if end < 0 else rest[:end]


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_normative_reference_is_the_one_core_sentence_and_skill_keeps_sub_1m_thresholds():
    assert REFERENCE.is_file()
    text = _flat(REFERENCE.read_text(encoding="utf-8"))
    assert (
        "A judgment seat does not read what a cheaper ledgered read delegate can "
        "digest; the delegate is read-only and its spawn is ledgered."
    ) in text
    skill = _flat((ROOT / "skills" / "orchestrate" / "SKILL.md").read_text(encoding="utf-8"))
    paragraph = skill[skill.index("For seats below the 1M context, source reads") :][:600]
    for threshold in ("35%", "60%", "75%"):
        assert threshold in paragraph
    assert "A 1M ROLL seat" in paragraph and "governed by its own card" in paragraph


def test_both_roll_kickoff_templates_carry_clause_4_byte_exact_and_annotation():
    sections = (
        _section(CHART_KICKOFF.read_text(encoding="utf-8"), "### 6. Emit the ROLL kickoff"),
        _section(
            HANDOFF.read_text(encoding="utf-8"),
            "### 5. Emit the NEXT-SESSION kickoff prompt",
        ),
    )
    for section in sections:
        assert CLAUSE_4 in section
        assert ANNOTATION in section
        assert UNDER_1M_READ_BUDGET in section.splitlines()
        assert "skills/orchestrate/references/seat-read-delegation.md" in section
        assert "`omp models`" in section
        assert "never guess or substitute" in section
        lowered = section.lower()
        assert "no sub-agents" not in lowered
        assert "no sub-processes" not in lowered


def test_every_seat_template_cites_the_normative_reference():
    second = SECOND_HARNESS.read_text(encoding="utf-8")
    roll = _section(second, "## ROLL orchestrator seat (OMP)")
    chart = _section(second, "## CHART seat rails")
    assert "seat-read-delegation.md" in roll
    assert "seat-read-delegation.md" in chart
