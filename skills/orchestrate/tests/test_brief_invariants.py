"""Records test for the brief invariants register and its one parser.

The register is skills/orchestrate/references/brief-invariants.md; the parser,
selector and every refusal are in skills/orchestrate/brief_invariants.py.
"""

from __future__ import annotations

import importlib.util
import itertools
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = ROOT / "skills" / "orchestrate" / "brief_invariants.py"
REGISTER = ROOT / "skills" / "orchestrate" / "references" / "brief-invariants.md"


def _load():
    name = "test_brief_invariants_module"
    spec = importlib.util.spec_from_file_location(name, MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bi = _load()


def rule(n: int | str, *, title: str = "A rule", applies: str = "all", cite: str = "see #1217",
         parts: list[str] | None = None) -> str:
    body = parts if parts is not None else [
        "- Rule: keep it.",
        "- Red test: break it and watch it fail.",
        f"- Cite: {cite}",
        f"- Applies: {applies}",
    ]
    return "\n".join([f"### I{n}: {title}", *body])


def register(*rules: str) -> str:
    return "# Register\n\nFree preamble text.\n\n" + "\n\n".join(rules) + "\n"


def refusal(text: str) -> str:
    with pytest.raises(bi.InvariantsError) as caught:
        bi.parse_register(text)
    return str(caught.value)


# --- the shipped register ---------------------------------------------------


def test_constants_are_the_ticket_values():
    assert bi.REGISTER_CAP == 12
    assert bi.BRIEF_CAP == 5
    assert bi.TAGS == ("guard", "merge-path", "parser", "launch", "concurrent", "all")
    assert bi.PART_LABELS == ("Rule", "Red test", "Cite", "Applies")


def test_shipped_register_parses_within_the_cap_and_every_rule_cites_a_pr():
    rules = bi.load_register()
    assert 1 <= len(rules) <= bi.REGISTER_CAP
    for item in rules:
        assert bi._CITE_RE.search(item.cite), item.rule_id
        assert set(item.tags) <= set(bi.TAGS)


def test_shipped_register_selects_at_most_five_rules_for_every_tag_subset():
    rules = bi.load_register()
    for size in range(len(bi.TAGS) + 1):
        for subset in itertools.combinations(bi.TAGS, size):
            chosen = bi.select(rules, subset)
            assert len(chosen) <= bi.BRIEF_CAP, subset


def test_shipped_register_carries_the_five_seed_rules_in_order():
    titles = [item.title for item in bi.load_register()]
    assert titles == [
        "Proofs bind to live or immutable state",
        "Text a lane or seat writes has a grammar before anything parses it",
        "The failure path after an irreversible step and every concurrent writer are stated",
        "Every rebuild or copy site honours the round's inputs",
        "After a main merge, re-read what main changed",
    ]


# --- caps -------------------------------------------------------------------


def test_twelve_rules_parse_and_a_thirteenth_is_refused():
    twelve = [rule(n) for n in range(1, 13)]
    assert len(bi.parse_register(register(*twelve))) == 12
    message = refusal(register(*twelve, rule(13)))
    assert message.startswith("invariants_over_cap (13 rules")


def test_a_selection_of_more_than_five_rules_is_refused():
    five = [rule(n) for n in range(1, 6)]
    assert len(bi.select(bi.parse_register(register(*five)), {"all"})) == 5
    six = bi.parse_register(register(*five, rule(6)))
    with pytest.raises(bi.InvariantsError) as caught:
        bi.select(six, {"all"})
    assert str(caught.value).startswith("invariants_brief_over_cap: 6")


def test_a_rendered_brief_with_more_than_five_rules_is_refused(tmp_path: Path):
    path = tmp_path / "register.md"
    path.write_text(register(*(rule(n) for n in range(1, 7))), encoding="utf-8")
    with pytest.raises(bi.InvariantsError) as caught:
        bi.builder_section("Row lines.\n", path)
    assert str(caught.value).startswith("invariants_brief_over_cap: 6")
    with pytest.raises(bi.InvariantsError):
        bi.review_section("README.md\n", path)


# --- fail-closed lines ------------------------------------------------------


def test_missing_register_is_refused(tmp_path: Path):
    with pytest.raises(bi.InvariantsError) as caught:
        bi.load_register(tmp_path / "absent.md")
    assert str(caught.value).startswith("invariants_register_unreadable")


def test_unreadable_register_is_refused(tmp_path: Path):
    (tmp_path / "dir.md").mkdir()
    with pytest.raises(bi.InvariantsError) as caught:
        bi.load_register(tmp_path / "dir.md")
    assert str(caught.value).startswith("invariants_register_unreadable")
    bad = tmp_path / "bad.md"
    bad.write_bytes(b"\xff\xfe not utf-8")
    with pytest.raises(bi.InvariantsError) as caught:
        bi.load_register(bad)
    assert str(caught.value).startswith("invariants_register_unreadable")


def test_rule_without_a_citation_is_refused():
    assert refusal(register(rule(1, cite="the stopgap list"))) == "invariants_cite_missing: I1"


@pytest.mark.parametrize("cite", ["PR#1217", "&#1217;", "issue #x"])
def test_cite_near_misses_are_refused(cite: str):
    assert refusal(register(rule(1, cite=cite))) == "invariants_cite_missing: I1"


@pytest.mark.parametrize("cite", ["#1217", "(#1229)", "smithadifd/claude-toolkit#1253", "see #1, #2"])
def test_cite_forms_are_accepted(cite: str):
    assert bi.parse_register(register(rule(1, cite=cite)))[0].cite == cite


GOOD = ["- Rule: keep it.", "- Red test: break it.", "- Cite: #1", "- Applies: all"]


@pytest.mark.parametrize(
    "parts",
    [
        GOOD[:3],  # Applies missing
        [GOOD[0], GOOD[2], GOOD[1], GOOD[3]],  # out of order
        ["- Rationale: why.", *GOOD[1:]],  # unknown label
        ["- Rule:", *GOOD[1:]],  # empty value
        ["- Rule:   ", *GOOD[1:]],  # whitespace-only value
        ["- rule: keep it.", *GOOD[1:]],  # wrong case
        ["  - Rule: keep it.", *GOOD[1:]],  # indented
        ["", *GOOD],  # blank line inside the rule
    ],
    ids=["missing", "order", "unknown", "empty", "blank-value", "case", "indent", "blank-line"],
)
def test_malformed_rule_is_refused(parts: list[str]):
    assert refusal(register(rule(1, parts=parts))).startswith("invariants_rule_malformed: I1")


def test_heading_without_a_title_is_refused():
    text = register(rule(1).replace("### I1: A rule", "### I1:"))
    assert refusal(text).startswith("invariants_rule_malformed: I1")


@pytest.mark.parametrize(
    "ids",
    [(1, 1), (2, 1), (0,), ("01",), (1, 3, 2)],
    ids=["duplicate", "descending", "zero", "leading-zero", "not-ascending"],
)
def test_bad_rule_ids_are_refused(ids: tuple):
    assert refusal(register(*(rule(n) for n in ids))).startswith("invariants_rule_id")


def test_gaps_in_ascending_ids_are_allowed():
    assert [item.rule_id for item in bi.parse_register(register(rule(1), rule(3)))] == ["I1", "I3"]


@pytest.mark.parametrize(
    "applies",
    [
        "guard, bogus", "Guard", "guard,", "", "guard merge-path",
        # The separator is exactly a comma and one space; any other spacing is refused.
        "guard,merge-path", "guard,  merge-path", "guard , merge-path",
    ],
)
def test_register_tag_outside_the_set_is_refused(applies: str):
    if applies == "":
        message = refusal(register(rule(1, applies="")))
        assert message.startswith("invariants_rule_malformed: I1")
        return
    assert refusal(register(rule(1, applies=applies))).startswith("invariants_tag_unknown: ")


def test_unknown_register_tag_is_named():
    assert refusal(register(rule(1, applies="guard, bogus"))) == "invariants_tag_unknown: bogus"


def test_unknown_tag_in_an_applies_row_line_is_refused():
    with pytest.raises(bi.InvariantsError) as caught:
        bi.builder_row_tags("Row.\nApplies: concurrent, nope\n")
    assert str(caught.value) == "invariants_tag_unknown: nope"


def test_two_applies_row_lines_are_refused():
    with pytest.raises(bi.InvariantsError) as caught:
        bi.builder_row_tags("Applies: concurrent\nApplies: parser\n")
    assert str(caught.value).startswith("invariants_applies_repeated")


def test_stray_text_between_rules_is_refused():
    text = register(rule(1) + "\n\nA note between rules.", rule(2))
    assert refusal(text).startswith("invariants_stray_text")


def test_stray_text_after_the_last_rule_is_refused():
    assert refusal(register(rule(1)) + "\nTrailing note.\n").startswith("invariants_stray_text")


def test_a_non_rule_heading_after_the_rules_is_stray_text():
    assert refusal(register(rule(1), "## Notes")).startswith("invariants_stray_text")


def test_preamble_is_free_text_and_blank_lines_may_separate_rules():
    text = "# Title\n\n### Not a rule heading\n- Rule: in the preamble\n\n" + rule(1) + "\n\n\n" + rule(2) + "\n\n"
    assert len(bi.parse_register(text)) == 2


# --- row tags and selection -------------------------------------------------


def test_row_tags_classify_the_trigger_sets():
    assert bi.builder_row_tags("Docs only: README.md.\n") == {"all"}
    assert bi.builder_row_tags("Edit scripts/merge-pr.sh.\n") == {"all", "guard", "merge-path"}
    assert bi.builder_row_tags("Edit skills/chart-wave/chart_brief_lint.py.\n") == {"all", "guard", "merge-path"}
    assert bi.builder_row_tags("Edit skills/_lib/sot_rows.py.\n") == {"all", "parser"}
    assert {"launch", "guard"} <= bi.builder_row_tags("Edit scripts/launch-seat.sh.\n")


def test_a_file_in_two_sets_gets_both_classes():
    # scripts/review_receipts.py is in GUARD_PATTERNS and PARSER_PATTERNS.
    assert bi.builder_row_tags("Edit scripts/review_receipts.py.\n") == {"all", "guard", "merge-path", "parser"}


def test_applies_row_line_adds_tags_for_a_builder_row_only():
    assert bi.builder_row_tags("README.md\nApplies: concurrent, parser\n") == {"all", "concurrent", "parser"}
    assert bi.review_row_tags("README.md\nApplies: concurrent\n") == {"all"}
    # A mid-line mention is not the row line.
    assert bi.builder_row_tags("README.md\nsee `Applies: parser`\n") == {"all"}


# --- near misses, generated from the grammar ---------------------------------
#
# Every labelled line has one exact form, `<prefix><Label>: <value>`. The
# generator below derives that form's near misses from its parts, so each
# accepted form (each part label, the heading, the row `Applies:` line) is
# checked against the same list.


def near_misses(prefix: str, label: str, value: str, bullets: tuple[str, ...]) -> list[tuple[str, str]]:
    """`(name, line)` near misses of the exact line `{prefix}{label}: {value}`."""
    exact = f"{prefix}{label}: {value}"
    forms = [
        ("no-space", f"{prefix}{label}:{value}"),
        ("two-spaces", f"{prefix}{label}:  {value}"),
        ("tab", f"{prefix}{label}:\t{value}"),
        ("swapcase", f"{prefix}{label.swapcase()}: {value}"),
        ("lower", f"{prefix}{label.lower()}: {value}"),
        ("upper", f"{prefix}{label.upper()}: {value}"),
        ("no-text", f"{prefix}{label}:"),
        ("no-text-space", f"{prefix}{label}: "),
        ("space-before-colon", f"{prefix}{label} : {value}"),
        ("bold-label", f"{prefix}**{label}:** {value}"),
        ("bold-line", f"**{prefix}{label}: {value}**"),
        ("indent", f"  {prefix}{label}: {value}"),
        *((f"bullet{index}", f"{bullet}{prefix}{label}: {value}") for index, bullet in enumerate(bullets)),
    ]
    seen: set[str] = {exact}
    out: list[tuple[str, str]] = []
    for name, line in forms:
        if line not in seen:
            seen.add(line)
            out.append((name, line))
    return out


PART_VALUES = {"Rule": "keep it.", "Red test": "break it.", "Cite": "#1", "Applies": "all"}


def _part_lines() -> list[str]:
    return [f"- {label}: {PART_VALUES[label]}" for label in bi.PART_LABELS]


# The part prefix "- " is itself a bullet: the second list replaces it.
PART_CASES = [
    (slot, name, line)
    for slot, label in enumerate(bi.PART_LABELS)
    for name, line in near_misses("- ", label, PART_VALUES[label], ())
] + [
    (slot, f"bullet-{name}", f"{bullet}{label}: {PART_VALUES[label]}")
    for slot, label in enumerate(bi.PART_LABELS)
    for name, bullet in (("none", ""), ("star", "* "), ("plus", "+ "), ("dash-two-spaces", "-  "))
]


def test_exact_part_lines_parse():
    parsed = bi.parse_register(register(rule(1, parts=_part_lines())))
    assert parsed[0].rule == "keep it." and parsed[0].cite == "#1" and parsed[0].tags == ("all",)


@pytest.mark.parametrize(
    "slot, name, line", PART_CASES, ids=[f"{bi.PART_LABELS[slot]}-{name}" for slot, name, _line in PART_CASES]
)
def test_part_line_near_miss_is_refused_by_name(slot: int, name: str, line: str):
    parts = _part_lines()
    parts[slot] = line
    assert refusal(register(rule(1, parts=parts))).startswith("invariants_rule_malformed: I1 ")
    # After the four parts, a part line (near miss or not) is malformed, not stray text.
    after = register(rule(1, parts=[*_part_lines(), line]))
    assert refusal(after).startswith("invariants_rule_malformed: I1 ")


@pytest.mark.parametrize("line", _part_lines())
def test_an_exact_part_line_after_the_four_parts_is_malformed(line: str):
    assert refusal(register(rule(1, parts=[*_part_lines(), line]))).startswith("invariants_rule_malformed: I1 ")


def heading_cases(n: int) -> list[tuple[str, str]]:
    """Near misses of the exact heading `### I{n}: A rule`."""
    return near_misses("### ", f"I{n}", "A rule", ("- ", "* ", "#", "")) + [
        ("depth-2", f"## I{n}: A rule"),
        ("no-depth-space", f"###I{n}: A rule"),
        ("i-space", f"### I {n}: A rule"),
    ]


HEADING_CASES = heading_cases(1)


def test_exact_heading_parses():
    assert bi.parse_register(register(rule(1)))[0].title == "A rule"


@pytest.mark.parametrize("name, heading", HEADING_CASES, ids=[name for name, _heading in HEADING_CASES])
def test_heading_near_miss_is_refused_by_name(name: str, heading: str):
    expected = "invariants_rule_malformed: I1 (line {}: heading near miss"
    body = rule(1).replace("### I1: A rule", heading, 1)
    # As the first heading: the near miss is not swallowed as preamble.
    assert refusal("# Register\n\n" + body + "\n").startswith(expected.format(3))
    # Before a real rule.
    assert refusal("# Register\n\n" + body + "\n\n" + rule(2) + "\n").startswith(expected.format(3))
    # After a real rule, in place of the next heading.
    later = rule(2).replace("### I2: A rule", dict(heading_cases(2))[name], 1)
    assert refusal("# Register\n\n" + rule(1) + "\n\n" + later + "\n").startswith(
        "invariants_rule_malformed: I2 (line 9: heading near miss"
    )


APPLIES_ROW_CASES = [
    # A row line's surrounding whitespace is stripped first, so an indent is the exact form.
    case for case in near_misses("", "Applies", "concurrent, parser", ("- ", "* ", "+ ")) if case[0] != "indent"
] + [
    ("no-tag-space", "Applies: concurrent,parser"),
    ("two-tag-spaces", "Applies: concurrent,  parser"),
    ("space-before-comma", "Applies: concurrent , parser"),
    ("no-comma", "Applies: concurrent parser"),
    ("trailing-comma", "Applies: concurrent,"),
]


def test_exact_applies_row_line_adds_its_tags():
    assert bi.builder_row_tags("README.md\nApplies: concurrent, parser\n") == {"all", "concurrent", "parser"}
    # Surrounding whitespace on a row line is stripped before the exact match.
    assert bi.builder_row_tags("README.md\n  Applies: concurrent  \n") == {"all", "concurrent"}


@pytest.mark.parametrize("name, line", APPLIES_ROW_CASES, ids=[name for name, _line in APPLIES_ROW_CASES])
def test_applies_row_line_near_miss_is_refused_by_name(name: str, line: str):
    with pytest.raises(bi.InvariantsError) as caught:
        bi.builder_row_tags(f"README.md\n{line}\n")
    assert str(caught.value) == f"invariants_applies_malformed: {line.strip()}"


def test_selection_is_tag_intersection_in_register_order():
    rules = bi.parse_register(register(
        rule(1, applies="parser"), rule(2, applies="guard, launch"), rule(3, applies="all"),
        rule(4, applies="concurrent"),
    ))
    assert [item.rule_id for item in bi.select(rules, {"all"})] == ["I3"]
    assert [item.rule_id for item in bi.select(rules, {"all", "launch", "parser"})] == ["I1", "I2", "I3"]
    assert [item.rule_id for item in bi.select(rules, {"concurrent"})] == ["I4"]


def test_builder_and_review_sections_render_the_same_selection():
    builder = bi.builder_section("Edit scripts/merge-pr.sh.\n")
    review = bi.review_section("scripts/merge-pr.sh\n")
    assert builder.startswith("## Invariants\n")
    assert review.startswith("## Check these first\n")
    ids = lambda text: [line.split(":")[0] for line in text.splitlines() if line.startswith("- **I")]
    assert ids(builder) == ids(review) == ["- **I1", "- **I2", "- **I3", "- **I4", "- **I5"]
    assert ids(bi.review_section("README.md\n")) == ["- **I5"]


# --- the CLI ----------------------------------------------------------------


def _scratch_tree(tmp_path: Path, register_text: str) -> Path:
    """A copy of the module, its loaders and a register, laid out like the repo."""
    root = tmp_path / "tree"
    for rel in (
        "skills/orchestrate/brief_invariants.py",
        "skills/orchestrate/design_block.py",
        "skills/orchestrate/row_paths.py",
        "scripts/review_receipts.py",
        "guard-paths.json",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, root / rel)
    shutil.copytree(ROOT / "guard-paths.d", root / "guard-paths.d")
    target = root / "skills/orchestrate/references/brief-invariants.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(register_text, encoding="utf-8")
    return root / "skills/orchestrate/brief_invariants.py"


def _cli(script: Path, paths: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), "render", "--paths-file", str(paths)],
        capture_output=True, text=True,
    )


def test_cli_renders_the_check_these_first_list(tmp_path: Path):
    paths = tmp_path / "touched.txt"
    paths.write_text("scripts/merge-pr.sh\n", encoding="utf-8")
    proc = _cli(MODULE_PATH, paths)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("## Check these first\n")
    assert "- **I1: Proofs bind to live or immutable state.**" in proc.stdout


@pytest.mark.parametrize(
    "text, name",
    [
        (register(*(rule(n) for n in range(1, 14))), "invariants_over_cap"),
        (register(*(rule(n) for n in range(1, 7))), "invariants_brief_over_cap: 6"),
        (register(rule(1, cite="none")), "invariants_cite_missing: I1"),
    ],
    ids=["over-cap", "brief-over-cap", "cite"],
)
def test_cli_refusal_exits_2_and_prints_nothing(tmp_path: Path, text: str, name: str):
    script = _scratch_tree(tmp_path, text)
    paths = tmp_path / "touched.txt"
    paths.write_text("README.md\n", encoding="utf-8")
    proc = _cli(script, paths)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert proc.stderr.startswith(f"brief_invariants: {name}")


def test_cli_refuses_a_missing_register(tmp_path: Path):
    script = _scratch_tree(tmp_path, "")
    (script.parent / "references" / "brief-invariants.md").unlink()
    paths = tmp_path / "touched.txt"
    paths.write_text("README.md\n", encoding="utf-8")
    proc = _cli(script, paths)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert proc.stderr.startswith("brief_invariants: invariants_register_unreadable")


def test_cli_refuses_when_the_trigger_set_cannot_load(tmp_path: Path):
    script = _scratch_tree(tmp_path, register(rule(1)))
    (script.parent / "design_block.py").unlink()
    paths = tmp_path / "touched.txt"
    paths.write_text("README.md\n", encoding="utf-8")
    proc = _cli(script, paths)
    assert proc.returncode == 2
    assert proc.stderr.startswith("brief_invariants: invariants_trigger_set_unreadable")


@pytest.mark.parametrize(
    "layout, reason",
    [("seats-folder-unregistered", "design_triggers_unregistered: "), ("bad-registration", "design_triggers_not_json: ")],
)
def test_cli_refuses_when_the_registration_folder_refuses(tmp_path: Path, layout: str, reason: str):
    """design_block.py refuses at import when the seats skill folder sits beside the
    skill with no registration, or a registration does not parse; the CLI names its
    own refusal with the loader's reason, on one line, and prints no traceback."""
    script = _scratch_tree(tmp_path, register(rule(1)))
    if layout == "seats-folder-unregistered":
        (script.parents[1] / "launch-seat").mkdir()
    else:
        (script.parent / "design-triggers.d").mkdir()
        (script.parent / "design-triggers.d" / "x.json").write_text("{", encoding="utf-8")
    paths = tmp_path / "touched.txt"
    paths.write_text("README.md\n", encoding="utf-8")
    proc = _cli(script, paths)
    assert proc.returncode == 2
    assert proc.stdout == ""
    [line] = proc.stderr.splitlines()
    assert line.startswith("brief_invariants: invariants_trigger_set_unreadable ("), line
    assert reason in line, line
    assert "Traceback" not in proc.stderr
