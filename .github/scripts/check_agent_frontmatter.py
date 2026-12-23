#!/usr/bin/env python3
"""Fail when an `agents/*.md` file's frontmatter is missing a required field,
pins a model outside this repo's documented set, ships a `tools:` list that
does not parse as a comma list, or carries a `description` over the runtime's
length ceiling.

WHY THIS EXISTS
---------------
`.github/workflows/skills-ci.yml`'s `pull_request.paths` filter did not
include `agents/**` before this check, so a pull request touching only
`agents/*.md` ran ZERO checks — not an advisory job, nothing. A change that
trimmed the 11 custom-agent one-line descriptions
landed exactly that way: a second-reviewer model caught a real trigger/
exclusion drop in `doc-writer.md` by hand, but nothing in CI would have if it
hadn't been looking. Every agent's frontmatter is a structural guard
delegation depends on — `tools:` is the allowlist a spawned agent is held to (`builder.md`
declares no `Task`/Agent tool on purpose; that line is the enforcement point),
`model:` is the pin `<standards>/model-routing.md` requires of every
headless/delegated caller — so a pull request could silently break any of the
eleven agents and merge green. This file is the missing check; the CI job it
ships with is `agent-frontmatter` in `skills-ci.yml`.

WHAT IT CHECKS, PER `agents/*.md` FILE
---------------------------------------
  * Frontmatter exists at all: the file opens with a bare `---` fence on line
    1 and that fence is later closed by another bare `---` line.
  * `name`, `description`, `model`, `tools` are all present with a non-empty
    value. `color` is deliberately NOT required: this repo's own
    `README.md` (# Adding a new agent) lists it alongside the other four, but
    nothing consumes it programmatically the way `tools:` gates a spawn or
    `model:` gates a pin, and requiring it would be a new rule nothing
    here asks for.
  * `model` is one of the three values `README.md`'s own "Adding a new agent"
    section documents: `model (haiku/sonnet/opus)`. This is NOT the full
    Claude Code runtime grammar, which also accepts `inherit` — that value is
    deliberately rejected here. Every agent in this repo pins its model
    explicitly today (the same binding model-routing.md holds every headless
    caller to), and accepting `inherit` would let a future agent quietly opt
    out of that pin with a green check rather than a reviewed choice.
  * `tools` parses as a comma-separated list: split on `,`, at least one
    element, every element non-empty after stripping surrounding whitespace,
    and each shaped like a bare identifier (`[A-Za-z][A-Za-z0-9]*` — the
    `PascalCase` shape every real tool name in this repo already has: `Bash`,
    `Read`, `WebFetch`, ...). The exact membership of Claude Code's tool
    registry is deliberately NOT validated against here — this is a PARSE
    check, not a registry check, the same presence-only stance
    `check_effort_pins.py` takes on `-m`'s value, and for the same reason: a
    registry lives in the runtime, not in this repo, and coupling this lint to
    it would tie this repo's checks to another repo's changes.
  * `description`'s value — folded per YAML block-scalar rules where it is
    written as one, exactly like `check_skill_descriptions.py` folds a
    skill's — is at or under that file's empirically-measured 1,536-character
    runtime ceiling (see its own docstring for how that number was derived).
    The folding logic is duplicated here in miniature rather than imported:
    both checkers are meant to run standalone with no cross-file coupling,
    matching `check_skill_descriptions.py`'s own no-dependency stance. No
    agent description is anywhere near the ceiling today (301 characters is
    the longest of the eleven), so this clause is dormant on the
    current tree and exists for the next one that drifts back up — the exact
    failure two skills (`chart-wave`, `policy-tuner`)
    already demonstrated.

SCOPE
-----
`agents/*.md` only, non-recursive — today's tree has no subdirectory under
`agents/`, and a nested file would otherwise be silently unscanned rather than
guessed about.

USAGE
-----
    python .github/scripts/check_agent_frontmatter.py [DIR]

`DIR` defaults to `agents`. Exit 0 = every agent file is clean. Exit 1 = at
least one is not, with every problem listed (a file with two problems reports
both — one broken field never masks another, the same per-item independence
`check_effort_pins.py` holds for invocations in a shared fence). Exit 2 = `DIR`
does not exist or holds no `*.md` file at all: the "green because it examined
nothing" failure mode, made unconditional here (no `--require-*` flag to
forget) because this checker has no legitimate empty-scan state — a repo with
no agents left would not be shipping this file's CI job either.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# The runtime's per-agent description budget, in Unicode characters. Same
# constant, same provenance, as check_skill_descriptions.py's CEILING — see
# that file's docstring for how 1,536 was measured off a live truncation
# rather than assumed. Agent descriptions render into the same always-on
# agent-type listing skill descriptions render into (README.md's own framing:
# "the always-on agent-type listing"), so the same ceiling applies.
CEILING = 1536

#: The three values this repo's own README documents (`README.md` #
#: "Adding a new agent": "model (haiku/sonnet/opus)"). `inherit` — a value the
#: Claude Code runtime itself accepts — is deliberately excluded; see the
#: module docstring's `model` bullet.
PINNED_MODELS = frozenset({"haiku", "sonnet", "opus"})

#: A required-field's raw value must not be exactly this (empty). Whitespace
#: only is treated as empty too, checked separately.
REQUIRED_FIELDS = ("name", "description", "model", "tools")

#: A tools-list element, PascalCase and no others: every real tool name in
#: this repo (`Bash`, `Read`, `Write`, `Edit`, `Glob`, `Grep`, `WebSearch`,
#: `WebFetch`) already has this shape.
TOOL_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")

FIELD_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):[ \t]*(.*)$")

#: The closing frontmatter fence: EXACTLY `---`, at column 0, with nothing
#: after it but optional trailing whitespace. Anchored with `(?m)` so `^`/`$`
#: match at each line boundary rather than only at the string's ends. Bare
#: `text.find("\n---", ...)` — this checker's first cut — matched any line
#: that merely STARTED with those three characters, including trailing prose
#: on the same line ("--- this is not a real closing fence, ..."), which
#: silently accepted an agent file whose frontmatter never actually closed.
#: Caught by review; regression fixture is fake_closing_fence.md.
CLOSE_FENCE_RE = re.compile(r"(?m)^---[ \t]*$")


class FrontmatterError(Exception):
    """A frontmatter shape this checker refuses to guess about."""


def _fold_block_scalar(lines: list[str], style: str, chomp: str) -> str:
    """Fold a YAML block scalar's content lines into its logical string value.

    Miniature duplicate of check_skill_descriptions.py's `_fold_block_scalar`
    — see that file's docstring for why folding is done here rather than via
    a dependency. `lines` have already had the block indentation stripped;
    blank lines are empty strings. `style` is '>' (folded) or '|' (literal);
    `chomp` is '', '-' or '+'.
    """
    trailing = 0
    while lines and lines[-1] == "":
        lines.pop()
        trailing += 1

    if not lines:
        return "\n" * trailing if chomp == "+" else ""

    if style == "|":
        body = "\n".join(lines)
    else:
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
        body = "".join(parts)

    if chomp == "-":
        return body
    if chomp == "+":
        return body + "\n" * (trailing + 1)
    return body + "\n"


def parse_frontmatter(text: str, path: str) -> dict[str, str]:
    """Parse a flat frontmatter block into {key: folded value}.

    Raises FrontmatterError for anything this checker will not guess about:
    a missing/unclosed fence, a non-`key: value` line, a duplicate key, a
    nested mapping, or a block-scalar header this checker does not implement.
    Values are returned already folded (plain scalars unquoted; block scalars
    folded per `_fold_block_scalar`).
    """
    if not text.startswith("---\n") and text != "---":
        raise FrontmatterError(f"{path}: does not start with a '---' frontmatter fence")
    m_close = CLOSE_FENCE_RE.search(text, 4)
    if m_close is None:
        raise FrontmatterError(f"{path}: frontmatter is never closed by a '---' fence")
    # m_close.start() is the offset of the closing fence line's own '-';
    # text[4:m_close.start()] is everything between the opening fence's
    # newline and that offset, i.e. the frontmatter body plus its own
    # trailing newline — identical in shape to the pre-fix `text[4:end+1]`
    # slice, just derived from a fence match that cannot be fooled by
    # trailing prose on the same line.
    block = text[4 : m_close.start()]
    lines = block.split("\n")

    fields: dict[str, str] = {}
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        m = FIELD_LINE_RE.match(line)
        if not m:
            raise FrontmatterError(f"{path}: line {i + 1} is not a top-level 'key: value' pair: {line!r}")
        key, value = m.group(1), m.group(2)
        if key in fields:
            raise FrontmatterError(f"{path}: duplicate key {key!r} in frontmatter")

        if value and value[0] not in "|>":
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                fields[key] = value[1:-1]
            else:
                fields[key] = value
            i += 1
            continue

        if not value:
            # Either a nested mapping (`tools:` followed by indented `- Bash`
            # lines) or a genuinely empty scalar. Neither is guessed about;
            # both are reported as "no value", which the caller renders as
            # the field being effectively absent.
            fields[key] = ""
            i += 1
            continue

        style, indicators = value[0], value[1:]
        chomp = ""
        for ch in indicators:
            if ch in "+-":
                chomp = ch
            elif ch == "#":
                break
            elif not ch.isspace():
                raise FrontmatterError(f"{path}: unrecognized block-scalar header '{value}' for {key!r}")

        raw: list[str] = []
        i += 1
        while i < n:
            nxt = lines[i]
            if nxt.strip() == "":
                raw.append("")
                i += 1
                continue
            if not nxt[0].isspace():
                break
            raw.append(nxt)
            i += 1
        if not any(raw):
            fields[key] = ""
            continue
        indent = min(len(r) - len(r.lstrip()) for r in raw if r.strip())
        stripped = [r[indent:] if r.strip() else "" for r in raw]
        fields[key] = _fold_block_scalar(stripped, style, chomp)

    return fields


def check_text(text: str, path: str) -> list[str]:
    """Return every problem found in one agent file's frontmatter (empty = clean)."""
    try:
        fields = parse_frontmatter(text, path)
    except FrontmatterError as exc:
        return [str(exc)]

    problems: list[str] = []

    for key in REQUIRED_FIELDS:
        if key not in fields or not fields[key].strip():
            problems.append(f"{path}: missing or empty required frontmatter field `{key}:`")

    if "model" in fields and fields["model"].strip():
        model = fields["model"].strip()
        if model not in PINNED_MODELS:
            problems.append(
                f"{path}: `model: {model}` is not in the pinned set "
                f"({', '.join(sorted(PINNED_MODELS))}) — see README.md \"Adding a new agent\""
            )

    if "tools" in fields and fields["tools"].strip():
        tools_raw = fields["tools"].strip()
        items = tools_raw.split(",")
        stripped_items = [t.strip() for t in items]
        if any(t == "" for t in stripped_items):
            problems.append(f"{path}: `tools:` does not parse as a comma list — empty element in {tools_raw!r}")
        else:
            bad = [t for t in stripped_items if not TOOL_TOKEN_RE.match(t)]
            if bad:
                problems.append(
                    f"{path}: `tools:` does not parse as a comma list — malformed element(s) "
                    f"{bad!r} in {tools_raw!r}"
                )

    if "description" in fields and fields["description"].strip():
        desc = fields["description"]
        # A folded scalar picks up exactly one trailing newline by the clip
        # chomping rule; a plain scalar has none. Strip at most one so both
        # forms are measured on their content, not on YAML's own bookkeeping.
        if desc.endswith("\n"):
            desc = desc[:-1]
        if len(desc) > CEILING:
            problems.append(
                f"{path}: `description` is {len(desc)} chars — {len(desc) - CEILING} over the "
                f"{CEILING}-character runtime ceiling"
            )

    return problems


def check_file(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    return check_text(text, str(path))


def check_dir(root: Path) -> dict[Path, list[str]]:
    """Return {path: [problems]} for every `*.md` directly under `root`."""
    out: dict[Path, list[str]] = {}
    for path in sorted(root.glob("*.md")):
        out[path] = check_file(path)
    return out


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path("agents")
    if not root.is_dir():
        print(f"error: no such directory: {root}", file=sys.stderr)
        return 2

    results = check_dir(root)
    if not results:
        print(f"error: no {root}/*.md files found — a green verdict here would mean nothing was checked", file=sys.stderr)
        return 2

    print(f"agent frontmatter lint ({len(results)} file(s) under {root}/, ceiling {CEILING} chars)\n")
    total_problems = 0
    for path in sorted(results):
        problems = results[path]
        if problems:
            print(f"  RED  {path}")
            for p in problems:
                print(f"        {p}")
            total_problems += len(problems)
        else:
            print(f"  ok   {path}")

    print()
    if total_problems:
        print(
            f"FAIL: {total_problems} problem(s) across "
            f"{sum(1 for p in results.values() if p)} file(s).\n\n"
            "Every agents/*.md needs `name`, `description`, `model` and `tools` in its "
            "frontmatter; `model` must be haiku/sonnet/opus; `tools` must be a comma list "
            "of bare identifiers; `description` must fit the 1,536-character runtime "
            "ceiling. There is no exemption mechanism — fix the frontmatter.",
            file=sys.stderr,
        )
        return 1

    print(f"OK: all {len(results)} agent frontmatter file(s) are clean.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
