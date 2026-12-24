"""Read a seat card together with the just-in-time files its `JIT:` lines name.

A seat card may keep part of a section in a sibling file that the seat reads
only at a trigger. The core names each such file on a line that starts with
`JIT: ` and links it as `[<file>.md](<file>.md)`. `card_corpus(kind)` reads
`seat-cards/<kind>.md`, follows every `JIT:` link and merges the files by
`## ` section: the core section's text first, then the JIT file's text under
the same heading. A JIT heading the core does not have is placed right after
the core section whose `JIT:` line names that file.

The corpus is what card tests assert against, so a clause pinned before a
split stays pinned after it wherever the clause now lives. A JIT file that is
missing, holds text outside its `## ` sections, or names a JIT file of its own
raises, so a broken link fails the tests instead of shrinking the corpus.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SEAT_CARDS = ROOT / "skills" / "orchestrate" / "references" / "seat-cards"

JIT_PREFIX = "JIT: "
JIT_LINK = re.compile(r"\[[^\]]+\]\(([A-Za-z0-9_.-]+\.md)\)")
HEADING = re.compile(r"^## (.+?)[ \t]*$", re.M)


def jit_lines(text: str) -> list[str]:
    """Every physical line of `text` that starts with `JIT: `."""
    return [line for line in text.splitlines() if line.startswith(JIT_PREFIX)]


def jit_targets(text: str) -> list[str]:
    """The file each `JIT:` line links, in order, once each."""
    targets: list[str] = []
    for line in jit_lines(text):
        match = JIT_LINK.search(line)
        if match is None:
            raise ValueError(f"JIT line links no sibling .md file: {line!r}")
        if match.group(1) not in targets:
            targets.append(match.group(1))
    return targets


def split_sections(text: str) -> tuple[str, list[tuple[str, str]]]:
    """(text before the first `## ` heading, [(heading, body), ...])."""
    marks = list(HEADING.finditer(text))
    if not marks:
        return text, []
    preamble = text[: marks[0].start()]
    sections = []
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        sections.append((mark.group(1), text[mark.end() + 1 : end]))
    return preamble, sections


def section(text: str, heading: str) -> str:
    """The body of the one `## <heading>` section of `text`."""
    bodies = [body for name, body in split_sections(text)[1] if name == heading]
    if len(bodies) != 1:
        raise AssertionError(f"expected one '## {heading}' section, found {len(bodies)}")
    return bodies[0]


def _join(first: str, second: str) -> str:
    return first.rstrip("\n") + "\n\n" + second


def corpus_from(core_path: Path) -> str:
    """The merged corpus of the card at `core_path` and its JIT files."""
    core = core_path.read_text(encoding="utf-8")
    preamble, sections = split_sections(core)
    merged = [[name, body] for name, body in sections]
    for target in jit_targets(core):
        jit_path = core_path.parent / target
        jit_text = jit_path.read_text(encoding="utf-8")
        jit_preamble, jit_sections = split_sections(jit_text)
        if jit_preamble.strip():
            raise ValueError(f"{target}: text outside a '## ' section")
        if not jit_sections:
            raise ValueError(f"{target}: no '## ' section")
        if jit_lines(jit_text):
            raise ValueError(f"{target}: a JIT file names no JIT file of its own")
        anchor = next(
            (i for i, (_, body) in enumerate(merged) if any(
                target in line for line in jit_lines(body)
            )),
            len(merged) - 1,
        )
        for name, body in jit_sections:
            for entry in merged:
                if entry[0] == name:
                    entry[1] = _join(entry[1], body)
                    break
            else:
                anchor += 1
                merged.insert(anchor, [name, body])
    out = preamble
    for name, body in merged:
        out += f"## {name}\n" + body.rstrip("\n") + "\n\n"
    return out


def card_corpus(kind: str, cards_dir: Path | None = None) -> str:
    """`seat-cards/<kind>.md` merged with every JIT file it names."""
    return corpus_from((cards_dir or SEAT_CARDS) / f"{kind}.md")
