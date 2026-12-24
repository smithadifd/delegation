#!/usr/bin/env python3
"""Fail when a skill's frontmatter `description:` exceeds the runtime ceiling.

WHY THIS EXISTS
---------------
The Claude Code runtime renders each skill's `description` into the skill
listing under a hard per-skill budget. Go over it and the listing truncates
mid-sentence, silently dropping whatever fell off the end — which in this
repo's descriptions is the trailing "Use when the user says ..." trigger block,
i.e. the exact text the runtime routes on. The failure is invisible: the skill
still loads, still works when invoked by name, and merely stops being *found*.

An earlier change fixed exactly this by trimming two descriptions, landing
chart-wave at 1,333 chars and session-handoff at 1,324. It held for eight
commits. Then chart-wave had drifted back to 1,728 and policy-tuner
had never been under, and both were once again truncated in a live listing.
A guard that exists only as a commit is not a guard. This is the assertion.

THE CEILING IS 1,536 CHARACTERS, MEASURED EMPIRICALLY
-----------------------------------------------------
Not inferred from documentation — read off a live truncation. A
running agent's skill listing carried both over-budget descriptions cut at:

    chart-wave    ... 'chart the next wave", "refi…'
    policy-tuner  ... 'reports the result back — neve…'

Both cuts land at exactly **1,535 characters of content plus a U+2026
ellipsis** = 1,536 characters emitted. The two prefixes come from unrelated
prose, so the shared 1,535 is the rule and not a coincidence. Their byte
counts also coincide at 1,551, but that IS a coincidence: chart-wave's prefix
carries 8 three-byte characters (+16 bytes) while policy-tuner's carries 7
three-byte and 2 two-byte ones (also +16). Two different compositions, same
overshoot. The invariant across both is the CHARACTER count.

So the unit here is characters (Unicode code points), matching how the earlier
trim was counted (1,333 and 1,324 chars) and a later independent
count of session-handoff at 1,530. A byte-denominated check would be a
different and stricter gate — session-handoff is 1,530 chars but 1,545 bytes —
and it would be measuring something the runtime does not look at.

The comparison is `> CEILING`, not `>=`: a description of exactly 1,536
characters is emitted whole (truncation replaces the 1,536th character with
the ellipsis only once there IS a 1,537th).

HOW IT MEASURES
---------------
The description is YAML, and every skill in this repo writes it as a folded
block scalar (`description: >`) wrapped across ~20 source lines. The number
that matters is the length of the *folded* value the runtime's YAML parser
produces — hard-wrap newlines fold to single spaces and cost one character
each, not one per source line. Counting raw file bytes would be wrong by
hundreds of characters (it would charge for leading indentation that YAML
strips) and would have scored the earlier trim as still failing.

Folding is implemented here in the standard library so this check adds no
dependency to the CI lane. When PyYAML happens to be importable, its parse is
used as an oracle and any disagreement is a hard error rather than a silent
divergence between two measurement paths.
"""

from __future__ import annotations

import sys
from pathlib import Path

# The runtime's per-skill description budget, in Unicode characters. See the
# module docstring for how this number was measured rather than assumed.
CEILING = 1536

# Descriptions this close to the ceiling are reported as a warning. They pass,
# but a single sentence added in the next PR would push them over, and the
# whole point of this file is that nobody notices when that happens.
NARROW_MARGIN = 100


class DescriptionError(Exception):
    """A SKILL.md this checker refuses to guess about."""


def _split_frontmatter(text: str, path: Path) -> str:
    """Return the raw YAML frontmatter block, without its `---` fences."""
    if not text.startswith("---\n"):
        raise DescriptionError(f"{path}: does not start with a '---' frontmatter fence")
    end = text.find("\n---", 3)
    if end == -1:
        raise DescriptionError(f"{path}: frontmatter is never closed by a '---' fence")
    return text[4 : end + 1]


def _fold_block_scalar(lines: list[str], style: str, chomp: str) -> str:
    """Fold a YAML block scalar's content lines into its logical string value.

    `lines` have already had the block indentation stripped; blank lines are
    empty strings. `style` is '>' (folded) or '|' (literal); `chomp` is '',
    '-' or '+'.
    """
    # Trailing blank lines are chomping's business, not the body's.
    trailing = 0
    while lines and lines[-1] == "":
        lines.pop()
        trailing += 1

    if not lines:
        return "\n" * trailing if chomp == "+" else ""

    if style == "|":
        body = "\n".join(lines)
    else:
        # Folded: a lone line break between two non-empty lines becomes a
        # single space; a run of N blank lines becomes N newlines.
        parts: list[str] = []
        chunk: list[str] = []
        blanks = 0
        for line in lines:
            if line == "":
                if chunk:
                    parts.append(" ".join(chunk))
                    chunk = []
                blanks += 1
                continue
            if blanks:
                parts.append("\n" * blanks)
                blanks = 0
            chunk.append(line)
        if chunk:
            parts.append(" ".join(chunk))
        # Join text chunks with nothing extra — the newline runs are already
        # their own entries, and a text chunk never directly abuts another.
        body = "".join(parts)

    if chomp == "-":
        return body
    if chomp == "+":
        return body + "\n" * (trailing + 1)
    return body + "\n"  # clip: exactly one trailing newline


def extract_description(text: str, path: Path) -> str:
    """Extract `description` from SKILL.md frontmatter as its folded value."""
    fm = _split_frontmatter(text, path)
    lines = fm.split("\n")

    for i, line in enumerate(lines):
        if not line.startswith("description:"):
            continue
        value = line[len("description:") :].strip()

        # Inline forms: plain, single-quoted or double-quoted on one line.
        if value and value[0] not in "|>":
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                return value[1:-1]
            return value

        if not value:
            raise DescriptionError(
                f"{path}: `description:` has no value and no block-scalar indicator"
            )

        style, indicators = value[0], value[1:]
        chomp = ""
        for ch in indicators:
            if ch in "+-":
                chomp = ch
            elif ch.isdigit():
                raise DescriptionError(
                    f"{path}: explicit block indentation indicator ('{value}') is not "
                    "supported by this checker — rewrite as a plain '>' block or teach "
                    "this script the rule rather than letting it mis-measure."
                )
            elif ch == "#":
                break
            elif not ch.isspace():
                raise DescriptionError(
                    f"{path}: unrecognized block-scalar header '{value}'"
                )

        # Collect the block: subsequent lines that are blank, or indented
        # deeper than the key (which sits at column 0 in frontmatter).
        raw: list[str] = []
        for nxt in lines[i + 1 :]:
            if nxt.strip() == "":
                raw.append("")
                continue
            if not nxt[0].isspace():
                break
            raw.append(nxt)
        if not any(raw):
            raise DescriptionError(f"{path}: `description:` block scalar is empty")

        indent = min(len(r) - len(r.lstrip()) for r in raw if r.strip())
        stripped = [r[indent:] if r.strip() else "" for r in raw]

        if style == ">" and any(
            s[:1].isspace() for s in stripped if s.strip()
        ):
            raise DescriptionError(
                f"{path}: folded scalar contains a more-indented line, whose folding "
                "rules this checker does not implement. Reflow the description to a "
                "uniform indent, or teach this script the rule — do not let it "
                "mis-measure."
            )

        return _fold_block_scalar(stripped, style, chomp)

    raise DescriptionError(f"{path}: frontmatter has no `description:` key")


def _oracle_check(text: str, path: Path, measured: str) -> None:
    """Cross-check the stdlib fold against PyYAML when it is importable."""
    try:
        import yaml  # type: ignore
    except ImportError:
        return
    try:
        parsed = yaml.safe_load(_split_frontmatter(text, path))
    except Exception:  # a YAML error is the linter's business, not ours
        return
    if not isinstance(parsed, dict) or "description" not in parsed:
        return
    expected = parsed["description"]
    if not isinstance(expected, str) or expected == measured:
        return
    raise DescriptionError(
        f"{path}: this checker's fold disagrees with PyYAML "
        f"({len(measured)} chars vs {len(expected)} chars). The stdlib folding "
        "in check_skill_descriptions.py is wrong for this file and must be "
        "fixed before its verdict can be trusted."
    )


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[2]
    paths = sorted([*root.glob("skills/*/SKILL.md"), *root.glob("integrations/*/SKILL.md"), *root.glob("jobs/*/SKILL.md")])
    if not paths:
        print(f"error: no skills/*/SKILL.md, integrations/*/SKILL.md or jobs/*/SKILL.md found under {root}", file=sys.stderr)
        return 1

    rows, over, narrow, errors = [], [], [], []
    for path in paths:
        name = path.parent.name
        try:
            text = path.read_text(encoding="utf-8")
            desc = extract_description(text, path)
            _oracle_check(text, path, desc)
        except DescriptionError as exc:
            errors.append(str(exc))
            continue
        chars = len(desc)
        rows.append((name, chars, len(desc.encode("utf-8")), CEILING - chars))
        if chars > CEILING:
            over.append((name, chars, path))
        elif CEILING - chars < NARROW_MARGIN:
            narrow.append((name, chars, CEILING - chars))

    # Always print every count, so a green run still shows the margins and the
    # next person to edit a description knows what they are working with.
    print(f"skill description lengths (ceiling {CEILING} characters)\n")
    print(f"  {'skill':<30} {'chars':>6} {'bytes':>6} {'margin':>7}")
    print(f"  {'-' * 30} {'-' * 6} {'-' * 6} {'-' * 7}")
    for name, chars, nbytes, margin in sorted(rows, key=lambda r: -r[1]):
        flag = "  OVER" if margin < 0 else ("  narrow" if margin < NARROW_MARGIN else "")
        print(f"  {name:<30} {chars:>6} {nbytes:>6} {margin:>+7}{flag}")
    print()

    for message in errors:
        print(f"error: {message}", file=sys.stderr)

    for name, chars, margin in narrow:
        print(
            f"warning: {name} is {chars} chars — only {margin} under the {CEILING} "
            "ceiling. One added sentence truncates its trigger block.",
            file=sys.stderr,
        )

    if over:
        print(
            f"\nFAIL: {len(over)} skill description(s) exceed the {CEILING}-character "
            "runtime ceiling.\n",
            file=sys.stderr,
        )
        for name, chars, path in over:
            excess = chars - CEILING
            print(
                f"  {name}: {chars} chars — {excess} over. "
                f"Trim {path.relative_to(root)}'s frontmatter description by at least "
                f"{excess} character{'' if excess == 1 else 's'}.",
                file=sys.stderr,
            )
        print(
            "\nThe runtime truncates an over-long description at 1,535 characters and\n"
            "appends an ellipsis, which silently eats the trailing \"Use when the user\n"
            "says ...\" trigger block — the text it routes on. Rewrite as routing text\n"
            "(what it is, when it fires, what it is NOT for) rather than a restated\n"
            "mini-spec, keeping EVERY trigger phrase and NOT-for exclusion; move\n"
            "mechanism detail into the skill body.\n",
            file=sys.stderr,
        )

    if errors or over:
        return 1
    print(f"OK: all {len(rows)} skill descriptions are within the {CEILING}-character ceiling.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
