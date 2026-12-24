"""Pin the pre-split headings and their step-local detail destinations."""

import os
import re
from pathlib import Path


SKILL_DIR = Path(os.environ.get("CHART_WAVE_SKILL_DIR", Path(__file__).resolve().parents[1]))

# Inventory of the pre-split Markdown anchors cited by skill consumers.
# Each heading remains in the short body and leads to its original detail.
ANCHORS = (
    ("## What this skill is (and is NOT)", "06-scope-and-sources.md"),
    ("## Sources", "06-scope-and-sources.md"),
    ("## Ceremony & merge-class (the Queue-row contract)", "00-ceremony-and-merge-class.md"),
    ("## Intent contracts (the v3 layer — `contract: v3`)", "01-intent-contracts.md"),
    ("### The block", "01-intent-contracts.md"),
    ("### INTENT — classified from observable triggers, not vibes", "01-intent-contracts.md"),
    ("### GOAL — and where the growth verdict does and doesn't apply", "01-intent-contracts.md"),
    ("### Where `UNRESOLVED` rows live", "01-intent-contracts.md"),
    ("## Elicitation demarcation (classify every question BEFORE batching it)", "02-elicitation-demarcation.md"),
    ("## Calibration binding (mode · tiers · ranked outcomes · the `TAG:` axis)", "03-calibration-binding.md"),
    ("### What binds — and only while it binds", "03-calibration-binding.md"),
    ("### The four states — resolve this FIRST, print the verdict always", "03-calibration-binding.md"),
    ("### The calibration print (mandatory in every state, including the clean one)", "03-calibration-binding.md"),
    ("### Fallback = the pre-calibration behavior, plus a flag", "03-calibration-binding.md"),
    ("### Row tags — `GROWTH` | `BAU` | `RECORDS`", "03-calibration-binding.md"),
    ("### Growth-share in the gate-split", "03-calibration-binding.md"),
    ("## LEAN posture (meter-board runway — printed at session open, before the survey)", "04-lean-posture.md"),
    ("### The trigger", "04-lean-posture.md"),
    ("### The print — mandatory every run: LEAN, NORMAL, or UNAVAILABLE", "04-lean-posture.md"),
    ("### Under LEAN — the session's named defaults", "04-lean-posture.md"),
    ("## Active-waves registry (the multi-wave layer — `## 0` of the PRIMARY SoT)", "05-active-waves-registry.md"),
    ("## Flow", "10-step-0-calibration.md"),
    ("### 0. Read the ratified calibration (CHART open — before the survey)", "10-step-0-calibration.md"),
    ("### 1. Locate the wave-SoT and the prior wave", "11-step-1-locate-sot.md"),
    ("### 2. Fan out the READ-ONLY survey (one pinned sub-agent per cluster)", "12-step-2-survey.md"),
    ("### 3. Synthesize (the MAIN LOOP's job — never an agent's)", "13-step-3-synthesize.md"),
    ("### 4. File fresh rows in the ledger", "14-step-4-write-queue.md"),
    ("### 5. Batch the CHART-close interview (the elicitation gate)", "15-step-5-interview.md"),
    ("### 6. Emit the ROLL kickoff (the self-feeding deliverable)", "16-step-6-kickoff.md"),
    ("### 7. Write-back (dry-run FIRST)", "17-step-7-write-back.md"),
    ("## When to run this (the CHART-vs-ROLL branch)", "90-when-to-run-and-model-selection.md"),
    ("## Model-selection for the emitted kickoff (ids come from the standard)", "90-when-to-run-and-model-selection.md"),
    ("## Safety rails (non-negotiable)", "91-safety-rails.md"),
    ("## Gotchas", "92-gotchas.md"),
    ("## Files", "93-files.md"),
)


def test_body_stays_within_portable_budget():
    size = (SKILL_DIR / "SKILL.md").stat().st_size
    assert size <= 15_000, f"skill body is {size} bytes; limit is 15,000"


def test_presplit_anchors_keep_step_local_chapters():
    body = (SKILL_DIR / "SKILL.md").read_text()
    lines = body.splitlines()
    for heading, filename in ANCHORS:
        assert lines.count(heading) == 1, f"missing or duplicate pre-split anchor: {heading}"
        index = lines.index(heading)
        level = len(heading) - len(heading.lstrip("#"))
        following = next(
            (i for i in range(index + 1, len(lines))
             if re.match(r"^#{1,3} ", lines[i])
             and len(lines[i]) - len(lines[i].lstrip("#")) <= level),
            len(lines),
        )
        section = "\n".join(lines[index + 1:following])
        assert f"references/{filename}" in section, f"{heading}: no link to {filename}"
        chapter = SKILL_DIR / "references" / filename
        assert chapter.is_file(), f"{heading}: missing {chapter}"
        assert heading in chapter.read_text().splitlines(), f"{heading}: missing from {filename}"


def test_every_body_chapter_is_linked_from_skill():
    body = (SKILL_DIR / "SKILL.md").read_text()
    for chapter in sorted((SKILL_DIR / "references").glob("[0-9][0-9]-*.md")):
        assert f"references/{chapter.name}" in body, f"orphan chapter: {chapter.name}"
    for link in re.findall(r"\]\(references/([0-9][0-9]-[^)]+\.md)\)", body):
        assert (SKILL_DIR / "references" / link).is_file(), f"broken chapter link: {link}"
