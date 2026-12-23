"""SKILL.md stays the invocation forms; the narrative lives in references/."""

import re
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SKILL = SKILL_DIR / "SKILL.md"
# SKILL.md is about 5.6 KB after the split (it was 20.5 KB). The cap leaves
# roughly half a KB of room for a new flag or refusal code without letting the
# narrative creep back in. Raised from 6207 by exactly the 240 bytes the
# DIRECTOR --worktree example added (LSH1).
MAX_SKILL_BYTES = 6447


def test_skill_md_under_byte_cap():
    size = len(SKILL.read_bytes())
    assert size <= MAX_SKILL_BYTES, (
        f"SKILL.md is {size} bytes, over the {MAX_SKILL_BYTES}-byte cap; "
        "move narrative into references/"
    )


def test_read_next_chapters_exist():
    text = SKILL.read_text(encoding="utf-8")
    assert "## Read next" in text, "SKILL.md must carry a Read next list"
    section = text.split("## Read next", 1)[1]
    names = re.findall(r"`(?:[^`]*/)?(\d\d-[a-z0-9-]+\.md)`", section)
    assert names, "Read next must name at least one chapter"
    for name in names:
        assert (SKILL_DIR / "references" / name).is_file(), f"missing chapter {name}"


def test_every_chapter_is_listed():
    text = SKILL.read_text(encoding="utf-8")
    section = text.split("## Read next", 1)[1]
    for chapter in sorted((SKILL_DIR / "references").glob("*.md")):
        assert chapter.name in section, f"{chapter.name} is not in Read next"


LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def test_relative_markdown_links_resolve():
    files = [SKILL] + sorted((SKILL_DIR / "references").glob("*.md"))
    for md in files:
        for target in LINK_RE.findall(md.read_text(encoding="utf-8")):
            if re.match(r"[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
                continue
            path = target.split("#", 1)[0]
            assert (md.parent / path).exists(), f"{md.name}: broken link {target}"


# The case that installs launch-seat with the real install.sh and follows the
# Read next pointers from the installed link lives beside the installer, in
# scripts/tests/test_install_integrations.py, so this suite needs no installer.
