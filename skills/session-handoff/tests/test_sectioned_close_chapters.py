from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
HANDOFF = ROOT / "skills" / "session-handoff"
REFERENCES = HANDOFF / "references"
SKILL = HANDOFF / "SKILL.md"
ORCHESTRATE = ROOT / "skills" / "orchestrate" / "SKILL.md"

SOT_END_TO_END_FORBIDDEN = (
    "read it in full and internalize its structure",
    "read the sot in full",
    "search the whole sot for the item",
    "grep over the whole sot",
    "walk the whole sot",
    "load the whole sot",
)

REMOVED_TEXT_SHAPE_RAILS = (
    "packet_url_write_rail.py",
    "observer_line_rail.py",
    "nul_byte_write_rail.py",
    "park_expiry_check.py",
    "ci_sweep_autodiff.py",
)
REMOVED_TEXT_SHAPE_RAIL_LABELS = ("NUL-byte",)

SOT_READING_CHAPTERS = (
    "04-flow-entrance.md",
    "11-step-01-locate-sot.md",
    "12-step-02-live-ground-truth.md",
    "13-step-02a-mature-pending-merges.md",
    "14-step-02b-decisions-terminality.md",
    "15-step-02c-backfill-contracts.md",
    "17-step-02e-draft-pr-review-gate.md",
    "20-step-03b-andrew-facing-layer.md",
    "22-step-04-look-ahead.md",
    "23-step-05-next-session-kickoff.md",
    "27-step-06b-ticket-lifecycle.md",
    "28-step-07-post-close-addendum.md",
)


def test_no_close_or_sweep_instruction_reads_the_sot_end_to_end():
    paths = [*REFERENCES.glob("*.md"), HANDOFF / "SKILL.md"]
    text = "\n".join(path.read_text() for path in paths)
    normalized = re.sub(r"\s+", " ", text).lower()
    for instruction in SOT_END_TO_END_FORBIDDEN:
        assert instruction not in normalized


def test_every_sot_reading_chapter_names_the_shared_cli():
    for name in SOT_READING_CHAPTERS:
        text = (REFERENCES / name).read_text()
        assert "sot_rows.py" in text, name
    assert "sot_rows.py" in (HANDOFF / "SKILL.md").read_text()


def test_cross_queue_rails_use_capped_match_lists_before_section_pages():
    for name in (
        "27-step-06b-ticket-lifecycle.md",
    ):
        text = (REFERENCES / name).read_text()
        assert "sot_rows.py grep" in text
        assert "160" in text
        assert "sot_rows.py section" in text or "section ..." in text


def test_default_close_shape_is_one_close_process():
    expected = "scripts/session-launch.sh close <ITEM>"
    text = re.sub(r"\s+", " ", SKILL.read_text(encoding="utf-8"))
    assert expected in text, f"{SKILL.name} must use the close socket for worked rows"
    assert "scripts/session-launch.sh close --no-worked-rows" in text
    assert "/session-handoff --write" in text
    assert "own delivery" in text
    receipt = re.sub(r"\s+", " ", (REFERENCES / "close-receipt.md").read_text(encoding="utf-8"))
    assert "/session-handoff --write" in receipt
    assert "own delivery" in receipt
    # The ROLL launches the close. A printed line is the exception and closes nothing.
    orchestrate = re.sub(r"\s+", " ", ORCHESTRATE.read_text(encoding="utf-8"))
    if "ROLL writes its own close in the same session" in orchestrate:
        raise AssertionError("ROLL must not close in the same session")
    last_act = orchestrate.split("**The ROLL's last act", 1)[1].split("### 10.", 1)[0]
    duty, exception = last_act.split("**One named exception: the launch is refused or not available.**")
    assert "BINDING — launches one fresh CLOSE process" in duty
    assert "the ROLL still launches the process" in duty
    assert "print" not in duty, "printing belongs to the named exception only"
    assert "Only then may a printed line be handed to a person" in exception
    assert "It leaves the close OWED; printing never counts as closing." in exception
    assert "Only the fresh process closes the track." in exception


def test_removed_close_steps_are_absent_from_flow_and_write_back():
    skill = re.sub(r"\s+", " ", SKILL.read_text(encoding="utf-8"))
    write_back = re.sub(
        r"\s+",
        " ",
        (REFERENCES / "25-step-06-write-back.md").read_text(encoding="utf-8"),
    )
    for token in ("10-step-00", "29-step-08", "30-step-09", "31-step-10"):
        assert token not in skill
        assert token not in write_back
    assert "SWEEP-trigger evaluation was removed" in skill
    assert "continuation.py" not in write_back


def test_write_back_keeps_meter_resample_rail():
    text = (REFERENCES / "25-step-06-write-back.md").read_text(encoding="utf-8")
    assert "step9_meter_resample.py" in text
    assert "both checks below" in text
    assert "Final meter resampling" in text
    assert "step9_meter_resample.py" in (
        REFERENCES / "93-files.md"
    ).read_text(encoding="utf-8")


def test_write_back_has_no_removed_script_invocations():
    text = (REFERENCES / "25-step-06-write-back.md").read_text(encoding="utf-8")
    assert "docs/harness-map/render.py --check" not in text
    assert "CYCLE VERDICT" not in text
    assert "continuation.py ready" not in text


def test_removed_text_shape_rails_are_absent_from_close_entrypoints():
    paths = (
        SKILL,
        REFERENCES / "25-step-06-write-back.md",
        REFERENCES / "23-step-05-next-session-kickoff.md",
        REFERENCES / "02-headless-mode.md",
    )
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for module in REMOVED_TEXT_SHAPE_RAILS:
            assert module not in text, f"{module} must remain retired from {path.name}"
        for label in REMOVED_TEXT_SHAPE_RAIL_LABELS:
            assert label not in text, f"{label} must remain retired from {path.name}"


def test_close_keeps_herald_answer_scan_removed_and_restored_rails_present():
    skill_chapters = re.findall(
        r"\|\s*\d+[a-z]*\s*\|[^|]*\|\s*`([^`]+)\.md`\s*\|",
        SKILL.read_text(encoding="utf-8"),
    )
    assert skill_chapters
    assert all((REFERENCES / f"{name}.md").is_file() for name in skill_chapters)

    allowed_herald_chapters = {
        "26-step-06a-wake-up-report",
    }
    sink_markers = (".herald/answers", "answers/")
    forbidden_answer_wording = re.compile(r"answer-sink.{0,40}(?:read|scan)", re.I)
    for name in skill_chapters:
        if name in allowed_herald_chapters:
            continue
        text = re.sub(
            r"\s+",
            " ",
            (REFERENCES / f"{name}.md").read_text(encoding="utf-8"),
        )
        text = text.replace("There is no answer-sink read in this restatement.", "")
        assert not any(marker in text for marker in sink_markers), name
        assert not forbidden_answer_wording.search(text), name

    chapter = (REFERENCES / "24-step-05b-needs-you-close.md").read_text(
        encoding="utf-8"
    )
    chapter_flat = re.sub(r"\s+", " ", chapter)
    rails = (REFERENCES / "91-safety-rails.md").read_text(encoding="utf-8")

    assert (
        "**The answer-sink read, unlike the escalation review, DOES run again here "
        "(BD5).**"
    ) not in chapter_flat
    assert "with no extra folder scan." in chapter_flat
    assert (
        "first place (CT11: the reviewer's flags always ship as drafted, in every "
        "mode), so there is no in-session live answer to subtract here."
    ) in chapter_flat
