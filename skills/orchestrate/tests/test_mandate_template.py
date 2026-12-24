from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
DIRECTOR_CARD = Path(
    os.environ.get(
        "DIRECTOR_CARD_PATH",
        str(ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "director.md"),
    )
)
LAUNCH_SEAT = ROOT / "scripts" / "launch-seat.sh"
MANDATE_TEMPLATE = Path(
    os.environ.get(
        "MANDATE_TEMPLATE_PATH",
        str(ROOT / "skills" / "orchestrate" / "references" / "mandate-template.md"),
    )
)


def card_mandate_sections(path: Path = DIRECTOR_CARD) -> list[str]:
    text = path.read_text(encoding="utf-8")
    _, mandate_marker, mandate_block = text.partition("## Mandate block\n")
    assert mandate_marker, "director card has no mandate block"
    _, fence_marker, fenced_template = mandate_block.partition("```markdown\n")
    assert fence_marker, "director card mandate block has no Markdown template"
    template, closing_fence, _ = fenced_template.partition("```\n")
    assert closing_fence, "director card mandate template has no closing fence"
    return [
        line.removeprefix("### ").strip()
        for line in template.splitlines()
        if line.startswith("### ")
    ]


def template_mandate_sections(path: Path = MANDATE_TEMPLATE) -> list[str]:
    text = path.read_text(encoding="utf-8")
    return [
        line.removeprefix("### ").strip()
        for line in text.splitlines()
        if line.startswith("### ")
    ]


def test_template_section_list_matches_director_card() -> None:
    card_sections = card_mandate_sections()
    template_sections = template_mandate_sections()
    assert template_sections == card_sections


FIXED_SECTIONS = ["Stop condition", "Pools and floors", "Freezes", "Escalation"]
PLACEHOLDER_LINE = re.compile(r"^(\d+\.\s+)?<.*>$")


def fill_section(text: str, heading: str, real_line: str) -> str:
    """Replace the first placeholder line under `heading` with a real line."""
    out: list[str] = []
    current = None
    done = False
    for line in text.splitlines():
        if line.startswith("### "):
            current = line.removeprefix("### ").strip()
        match = PLACEHOLDER_LINE.match(line)
        if current == heading and match and not done:
            out.append((match.group(1) or "") + real_line)
            done = True
            continue
        out.append(line)
    assert done, f"template has no placeholder line under {heading!r}"
    return "\n".join(out) + "\n"


def launch_unattended_director(tmp_path: Path, mandate: Path) -> subprocess.CompletedProcess[str]:
    """Run the real launcher's dry-run for an unattended director on scratch paths."""
    home = tmp_path / "home"
    cwd = tmp_path / "cwd"
    scratch = tmp_path / "scratch"
    for directory in (home, cwd, scratch):
        directory.mkdir(exist_ok=True)
    brief = tmp_path / "brief.md"
    brief.write_text("director brief\n", encoding="utf-8")
    return subprocess.run(
        [
            "bash",
            str(LAUNCH_SEAT),
            "launch",
            "--kind",
            "DIRECTOR",
            "--harness",
            "claude",
            "--model",
            "claude-opus-5-5",
            "--mode",
            "unattended",
            "--mandate",
            str(mandate),
            "--cwd",
            str(cwd),
            "--brief",
            str(brief),
            "--scratch",
            str(scratch),
            "--name",
            "director-test",
            "--dry-run",
            "--no-census",
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "HOME": str(home)},
        timeout=120,
        check=False,
    )


def test_template_with_only_contingencies_filled_is_refused(tmp_path: Path) -> None:
    filled = fill_section(
        MANDATE_TEMPLATE.read_text(encoding="utf-8"),
        "Contingencies",
        'Lower the floor at 15%? No.',
    )
    mandate = tmp_path / "mandate.md"
    mandate.write_text(filled, encoding="utf-8")

    result = launch_unattended_director(tmp_path, mandate)

    assert result.returncode == 2 and "launch_seat_director_mandate_section_empty" in result.stderr, (
        "a template copy with only Contingencies filled must be refused as an empty "
        f"section; got rc={result.returncode} stdout={result.stdout!r} stderr={result.stderr!r}"
    )


@pytest.mark.parametrize("unfilled", FIXED_SECTIONS)
def test_each_unfilled_fixed_section_is_refused(tmp_path: Path, unfilled: str) -> None:
    # Every other section is filled, so only this section's own guidance line can
    # let an unedited section through.
    filled = MANDATE_TEMPLATE.read_text(encoding="utf-8")
    for heading in [*FIXED_SECTIONS, "Contingencies"]:
        if heading != unfilled:
            filled = fill_section(filled, heading, "Lower the floor at 15%? No.")
    mandate = tmp_path / "mandate.md"
    mandate.write_text(filled, encoding="utf-8")

    result = launch_unattended_director(tmp_path, mandate)

    assert result.returncode == 2 and "launch_seat_director_mandate_section_empty" in result.stderr, (
        f"a template copy with only the {unfilled!r} section unfilled must be refused as an "
        f"empty section; got rc={result.returncode} stdout={result.stdout!r} stderr={result.stderr!r}"
    )


def test_template_with_every_section_filled_passes_mandate_validation(tmp_path: Path) -> None:
    filled = MANDATE_TEMPLATE.read_text(encoding="utf-8")
    for heading, real_line in zip(
        FIXED_SECTIONS,
        [
            "Halt at 18:00 by `date`.",
            "Hold every pool above a 20% floor.",
            "No freezes in force.",
            "Ping only when a pool is exhausted.",
        ],
    ):
        filled = fill_section(filled, heading, real_line)
    filled = fill_section(filled, "Contingencies", "Lower the floor at 15%? No.")
    mandate = tmp_path / "mandate.md"
    mandate.write_text(filled, encoding="utf-8")

    result = launch_unattended_director(tmp_path, mandate)

    assert "launch_seat_director_mandate" not in result.stderr, (
        "a fully filled mandate must clear mandate validation; "
        f"got rc={result.returncode} stderr={result.stderr!r}"
    )
    assert result.returncode == 0, (
        f"the dry-run must succeed past mandate validation; got rc={result.returncode} "
        f"stderr={result.stderr!r}"
    )
