#!/usr/bin/env python3
"""The one parser and selector for the brief invariants register.

The register is `references/brief-invariants.md` beside this file.
`scripts/mk-builder-brief.py` imports this module and renders the rules a
row selects as the builder brief's `## Invariants` section;
`references/review-briefs/mk-review.sh` calls the CLI below and renders the
same selection, from a pull request's touched files, as the review brief's
"Check these first" list. No other code parses the register.

Invariant: every builder brief and every mk-review.sh review brief carries
exactly the register rules whose `Applies:` tags meet the row's tags, at
most `BRIEF_CAP`, read from one parsed register. A register that does not
parse renders no brief at all.

Observable inputs: the register file text; for a builder brief, the row-lines
text (its path tokens, classified by the trigger sets in `design_block.py`,
plus one optional `Applies:` row line); for a review brief, the touched file
paths, classified by the same function.

Grammar
-------

One exact-match rule. Every labelled line has one exact form,
`<prefix><Label>: <value>`: the prefix and label as written below (case
included), then a colon, exactly one space and a non-empty value with no
leading whitespace. A line's label is its text before the first colon once
surrounding whitespace, one list bullet (`-`, `*`, `+`), bold markers, runs
of inner whitespace and case are set aside. A line whose label reads as one
of the forms below but that is not that form's exact text is a near miss,
and refuses by name: no space, two spaces or a tab after the colon, another
case, a colon with no text, a space before the colon, a bullet, bold, an
indent. `_read_line` is the one function that applies this rule; every
labelled line in the register and in row lines goes through it.

Register. A preamble of free text, then rules. Each rule is a heading line,
exactly `### I<n>: <title>` (its label reads `#... i<n>`), followed directly
by exactly four part lines in the order `PART_LABELS` gives, each exactly
`- <Label>: <text>`: `- Rule: <text>`, `- Red test: <text>`,
`- Cite: <text>` and `- Applies: <tag>[, <tag>]...`. The first line whose
label reads as a heading, exact or near miss, ends the preamble; a near-miss
heading anywhere refuses. `<n>` is a positive decimal integer without
leading zeros, unique and ascending. A Cite holds at least one pull request
reference, `#<digits>` or `owner/repo#<digits>`, not preceded by a word
character or `&`. Tags come from `TAGS`, separated by a comma and one space.
After a rule's four lines only blank lines may follow until the next heading
or the end; a part line there, exact or near miss, refuses as malformed.
Trailing whitespace on a register line is ignored; leading whitespace is
not. Part-labelled lines in the preamble are free text: they belong to no
rule.

Row tags. `all`, always; `guard` and `merge-path` when the text names a
file in `GUARD_PATTERNS` or `CHECKER_PATTERNS`; `parser` for
`PARSER_PATTERNS`; `launch` for `LAUNCH_PATTERNS`. For a builder brief, also
the tags of one row line, exactly `Applies: <tag>[, <tag>]...` once the
line's surrounding whitespace is stripped (tags separated by a comma and
one space). A row line whose label reads `applies` but that is not that
exact form is a near miss. A path the path grammar refuses names no class;
`mk-builder-brief.py` has already refused it through the DESIGN check.

Selection. A rule is selected when its tags and the row's tags share a
member. Selected rules keep register order.

Fail-closed default: every refusal raises `InvariantsError`, whose message
starts with the refusal name; the CLI prints it and exits 2 with nothing on
stdout:
  - `invariants_register_unreadable` - the register is missing or unreadable;
  - `invariants_over_cap` - more than `REGISTER_CAP` rules;
  - `invariants_rule_id` - an id that is zero, has a leading zero, repeats or
    does not ascend;
  - `invariants_rule_malformed: I<n>` - a heading near miss (a heading
    without a title among them), a part missing, out of order, unknown,
    empty or a near miss, or a part line after a rule's four parts;
  - `invariants_stray_text` - any other non-blank line after a rule's four
    lines that is not the next heading;
  - `invariants_cite_missing: I<n>` - a Cite with no pull request reference;
  - `invariants_tag_unknown: <tag>` - a tag outside `TAGS`, in the register
    or an `Applies:` row line;
  - `invariants_applies_malformed: <line>` - an `Applies:` row line near miss;
  - `invariants_applies_repeated` - a row with more than one `Applies:` line;
  - `invariants_brief_over_cap: <n>` - a selection of more than `BRIEF_CAP`;
  - `invariants_trigger_set_unreadable` - `design_block.py` cannot be loaded.
Within the register, the rule count (every heading-labelled line, exact or
near miss) is checked first, then each heading in text order: near miss, id,
parts, stray text, Cite, tags. Within a row, `Applies:` near misses are
checked line by line, then the count of `Applies:` lines, then their tags.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

REGISTER = Path(__file__).resolve().parent / "references" / "brief-invariants.md"
DESIGN_BLOCK_PATH = Path(__file__).resolve().parent / "design_block.py"

# The most rules the register may hold.
REGISTER_CAP = 12
# The most rules one brief may carry.
BRIEF_CAP = 5
# The closed tag set.
TAGS = ("guard", "merge-path", "parser", "launch", "concurrent", "all")
# The four part labels, in order.
PART_LABELS = ("Rule", "Red test", "Cite", "Applies")

TAG_ALL = TAGS[5]
TAGS_GUARD = (TAGS[0], TAGS[1])
TAG_PARSER = TAGS[2]
TAG_LAUNCH = TAGS[3]

_CITE_RE = re.compile(r"(?:^|[^\w&])(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#[0-9]+(?![0-9A-Za-z_])")
_APPLIES_LABEL = PART_LABELS[3]
# The separator between tags.
_TAG_SEPARATOR = ", "
# One optional list bullet (bold markers are set aside first).
_BULLET_RE = re.compile(r"^(?:[-+]|\*(?!\*))\s*")


def _unbold(text: str) -> str:
    return text.replace("**", "").replace("__", "")


@dataclass(frozen=True)
class _Form:
    """One labelled line form: the label a line reads as, and the form's exact text."""

    label: re.Pattern[str]
    exact: re.Pattern[str]


def _form(prefix: str, label: str, label_key: str, value: str) -> _Form:
    """`<prefix><label>: <value>` exactly; a line whose label fullmatches `label_key` is a near miss."""
    return _Form(re.compile(label_key), re.compile(f"{prefix}{label}: (?P<value>{value})"))


def _plain_form(prefix: str, label: str, value: str) -> _Form:
    return _form(prefix, re.escape(label), re.escape(label.casefold()), value)


_TEXT = r"\S.*"
_TAG_LIST = r"[^,\s]+(?:" + re.escape(_TAG_SEPARATOR) + r"[^,\s]+)*"
_HEADING_FORM = _form("### ", "I(?P<n>[0-9]+)", r"#+ ?i ?(?P<n>[0-9]+)", _TEXT)
_PART_FORMS = tuple(_plain_form("- ", label, _TEXT) for label in PART_LABELS)
_APPLIES_ROW_FORM = _plain_form("", _APPLIES_LABEL, _TAG_LIST)


def _label_of(line: str) -> str | None:
    """A line's label: its text before the first colon, bullet, bold, spacing and case set aside."""
    text = _BULLET_RE.sub("", _unbold(line.strip()).strip(), count=1).strip()
    label, colon, _value = text.partition(":")
    if not colon:
        return None
    return " ".join(label.split()).casefold()


def _read_line(line: str, form: _Form) -> tuple[str, re.Match[str] | None]:
    """`("exact", match)`, `("near", label match)` for a near miss, or `("other", None)`."""
    exact = form.exact.fullmatch(line)
    if exact is not None:
        return "exact", exact
    label = _label_of(line)
    near = form.label.fullmatch(label) if label is not None else None
    if near is not None:
        return "near", near
    return "other", None


class InvariantsError(Exception):
    """A named refusal; the message starts with the refusal name."""


@dataclass(frozen=True)
class Rule:
    number: int
    title: str
    rule: str
    red_test: str
    cite: str
    tags: tuple[str, ...]

    @property
    def rule_id(self) -> str:
        return f"I{self.number}"


def parse_tags(value: str) -> tuple[str, ...]:
    """A tag list separated by a comma and one space; refuse any tag outside TAGS."""
    tags = tuple(value.split(_TAG_SEPARATOR))
    for tag in tags:
        if tag not in TAGS:
            raise InvariantsError(f"invariants_tag_unknown: {tag or '<empty>'}")
    return tags


def parse_register(text: str) -> tuple[Rule, ...]:
    """Every rule in the register text, in order; refuse anything off-grammar."""
    lines = [line.rstrip() for line in text.splitlines()]
    headings = [_read_line(line, _HEADING_FORM) for line in lines]
    starts = [index for index, (kind, _match) in enumerate(headings) if kind != "other"]
    if len(starts) > REGISTER_CAP:
        raise InvariantsError(
            f"invariants_over_cap ({len(starts)} rules; the register holds at most {REGISTER_CAP})"
        )
    rules: list[Rule] = []
    previous = 0
    for position, start in enumerate(starts):
        kind, heading = headings[start]
        assert heading is not None
        digits = heading.group("n")
        if kind != "exact":
            raise InvariantsError(
                f"invariants_rule_malformed: I{digits} (line {start + 1}: heading near miss "
                f"{lines[start].strip()!r}; the form is '### I<n>: <title>')"
            )
        number = int(digits)
        if number < 1 or digits != str(number) or number <= previous:
            raise InvariantsError(
                f"invariants_rule_id (I{digits} at line {start + 1}: ids are positive, unique and ascending)"
            )
        previous = number
        rule_id = f"I{number}"
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        region = lines[start:end]
        values: list[str] = []
        for offset, (label, form) in enumerate(zip(PART_LABELS, _PART_FORMS), 1):
            line = region[offset] if offset < len(region) else ""
            kind, part = _read_line(line, form)
            if kind != "exact":
                raise InvariantsError(
                    f"invariants_rule_malformed: {rule_id} (line {start + offset + 1}: expected '- {label}: <text>')"
                )
            assert part is not None
            values.append(part.group("value"))
        for offset in range(len(PART_LABELS) + 1, len(region)):
            line = region[offset]
            if any(_read_line(line, form)[0] != "other" for form in _PART_FORMS):
                raise InvariantsError(
                    f"invariants_rule_malformed: {rule_id} (line {start + offset + 1}: a part line after the four parts)"
                )
            if line.strip():
                raise InvariantsError(f"invariants_stray_text (line {start + offset + 1})")
        rule_text, red_test, cite, applies = values
        if _CITE_RE.search(cite) is None:
            raise InvariantsError(f"invariants_cite_missing: {rule_id}")
        rules.append(
            Rule(number, heading.group("value"), rule_text, red_test, cite, parse_tags(applies))
        )
    return tuple(rules)


def load_register(path: Path = REGISTER) -> tuple[Rule, ...]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise InvariantsError(f"invariants_register_unreadable ({path}: {exc})") from exc
    return parse_register(text)


@lru_cache(maxsize=1)
def _design_block() -> Any:
    name = "brief_invariants_design_block"
    try:
        spec = importlib.util.spec_from_file_location(name, DESIGN_BLOCK_PATH)
        if spec is None or spec.loader is None:
            raise InvariantsError(f"invariants_trigger_set_unreadable (cannot load {DESIGN_BLOCK_PATH})")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except InvariantsError:
        raise
    except Exception as exc:  # any load failure refuses
        raise InvariantsError(f"invariants_trigger_set_unreadable ({DESIGN_BLOCK_PATH}: {exc})") from exc
    return module


def path_tags(text: str) -> frozenset[str]:
    """`all`, plus the class tags of every trigger file the text's path tokens name."""
    design_block = _design_block()
    try:
        patterns = tuple(design_block.trigger_patterns())
        parser = tuple(design_block.PARSER_PATTERNS)
        checker = tuple(design_block.CHECKER_PATTERNS)
        launch = tuple(design_block.LAUNCH_PATTERNS)
        # trigger_patterns() is GUARD_PATTERNS, then PARSER, CHECKER and LAUNCH.
        guard = patterns[: len(patterns) - len(parser) - len(checker) - len(launch)] + checker
        matches = design_block.trigger_matches(text)
        classes = ((TAGS_GUARD, guard), ((TAG_PARSER,), parser), ((TAG_LAUNCH,), launch))
        tags = {TAG_ALL}
        for piece, _pattern in matches:
            for names, class_patterns in classes:
                if design_block.token_triggers(piece, class_patterns) is not None:
                    tags.update(names)
    except design_block.DesignBlockError as exc:
        raise InvariantsError(f"invariants_trigger_set_unreadable ({exc})") from exc
    return frozenset(tags)


def applies_tags(text: str) -> frozenset[str]:
    """The tags of the row's one optional `Applies:` line; a near miss refuses."""
    found: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        kind, match = _read_line(stripped, _APPLIES_ROW_FORM)
        if kind == "near":
            raise InvariantsError(f"invariants_applies_malformed: {stripped}")
        if kind == "exact":
            assert match is not None
            found.append(match.group("value"))
    if len(found) > 1:
        raise InvariantsError(f"invariants_applies_repeated ({len(found)} Applies: lines; a row has at most one)")
    if not found:
        return frozenset()
    return frozenset(parse_tags(found[0]))


def builder_row_tags(row_text: str) -> frozenset[str]:
    return path_tags(row_text) | applies_tags(row_text)


def review_row_tags(paths_text: str) -> frozenset[str]:
    return path_tags(paths_text)


def select(rules: Iterable[Rule], row_tags: Iterable[str]) -> tuple[Rule, ...]:
    tags = set(row_tags)
    chosen = tuple(rule for rule in rules if tags.intersection(rule.tags))
    if len(chosen) > BRIEF_CAP:
        raise InvariantsError(
            f"invariants_brief_over_cap: {len(chosen)} (a brief carries at most {BRIEF_CAP} rules)"
        )
    return chosen


def _ordered(tags: Iterable[str]) -> str:
    present = set(tags)
    return ", ".join(tag for tag in TAGS if tag in present)


def _rule_line(rule: Rule) -> str:
    return (
        f"- **{rule.rule_id}: {rule.title}.** {rule.rule} "
        f"Red test: {rule.red_test} Cite: {rule.cite}"
    )


def builder_section(row_text: str, path: Path = REGISTER) -> str:
    """The builder brief's `## Invariants` section for these row lines."""
    tags = builder_row_tags(row_text)
    rules = select(load_register(path), tags)
    lines = [
        "## Invariants",
        "",
        f"The register rules for this row's class (row tags: {_ordered(tags)}). Keep each one, "
        "and add the test it names, which goes red when a change breaks it.",
        "",
    ]
    lines.extend(_rule_line(rule) for rule in rules)
    return "\n".join(lines)


def review_section(paths_text: str, path: Path = REGISTER) -> str:
    """The review brief's "Check these first" list for these touched paths."""
    tags = review_row_tags(paths_text)
    rules = select(load_register(path), tags)
    lines = [
        "## Check these first",
        f"The invariants register rules for the touched files' class (tags: {_ordered(tags)}). "
        "Check the diff against each one before the required checks below; a change that breaks "
        "one, or adds no test that goes red when it breaks, is a finding.",
    ]
    lines.extend(_rule_line(rule) for rule in rules)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the brief invariants register.")
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render", help="the review brief's Check these first list")
    render.add_argument("--paths-file", required=True, help="touched file paths, one per line")
    args = parser.parse_args(argv)
    try:
        try:
            paths_text = Path(args.paths_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise InvariantsError(f"invariants_paths_unreadable ({args.paths_file}: {exc})") from exc
        section = review_section(paths_text)
    except InvariantsError as exc:
        sys.stderr.write(f"brief_invariants: {exc}\n")
        return 2
    sys.stdout.write(section + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
