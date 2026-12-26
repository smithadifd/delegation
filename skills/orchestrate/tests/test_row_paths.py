"""The closed path grammar a row's text is read by (row_paths.py), and its
two callers: `pre_seat_lint.py --at-chart` and `scripts/mk-builder-brief.py`."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
LINT = ROOT / "skills" / "orchestrate" / "pre_seat_lint.py"
BRIEF = ROOT / "scripts" / "mk-builder-brief.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


RP = _load("row_paths_test_row_paths", ROOT / "skills" / "orchestrate" / "row_paths.py")
DB = _load("design_block_test_row_paths", ROOT / "skills" / "orchestrate" / "design_block.py")
PATTERNS = DB.trigger_patterns()

CHAR = "character {!r} outside [A-Za-z0-9._*-] (a glob is * or ** only)"
DOT = "`.` or `..` segment (write the path from the repo root)"
SUFFIX = "suffix: only :N, :N-M, ::name or #N after the path"
URL = "URL names a trigger file ({}); write the repo path beside it"
EMPTY_PATH = "empty path"
EMPTY_SEGMENT = "empty segment (//)"

FULL_BLOCK = (
    "DESIGN:\n"
    "- Invariant: a merge never lands without both receipts on the head.\n"
    "- Observable inputs: the two receipt files and the head sha.\n"
    "- Grammar: a 40-hex head sha and one receipt per family.\n"
    "- Fail-closed default: a missing or stale receipt refuses the merge.\n"
)
CELL_BLOCK = (
    "<br>DESIGN:<br>- Invariant: a<br>- Observable inputs: b<br>- Grammar: c"
    "<br>- Fail-closed default: d<br> TAG: BAU - why"
)


def scan(text: str, patterns: tuple[str, ...] = PATTERNS):
    return RP.scan(text, patterns, DB._excluded_for)


def outcome(piece: str, patterns: tuple[str, ...] = PATTERNS) -> tuple[str, ...]:
    """('refuse', cause) | ('trigger', pattern) | ('path',) | ('word',) for one
    piece, written between two words; the lexer reads it as `lexed`."""
    [lexed] = RP.pieces(piece)
    result = scan(f"see {piece} here", patterns)
    if result.refusals:
        [refusal] = result.refusals
        assert refusal.piece == lexed, (refusal.piece, lexed)
        return ("refuse", refusal.reason)
    if result.triggers:
        [(found, pattern)] = result.triggers
        assert found == lexed, (found, lexed)
        return ("trigger", pattern)
    if result.paths:
        return ("path",)
    return ("word",)


# --- accepted forms (design § 5, the widened rows) ------------------------------


@pytest.mark.parametrize(
    "piece, expected",
    [
        # Roots and a leading variable: matched by trailing part.
        ("~/code/claude-toolkit/scripts/merge-pr.sh", ("trigger", "scripts/merge-pr.sh")),
        ("/Users/someone/code/claude-toolkit/scripts/review", ("trigger", "scripts/review")),
        ("$HOME/.claude/settings.json", ("trigger", "**/.claude/settings.json")),
        ("~/work/notes.md", ("path",)),
        ("/Users/someone/notes.md", ("path",)),
        # Placeholders: a segment, or glued inside one; each is `*` when matching.
        ("scripts/<x>", ("trigger", "scripts/review")),
        ("<ID>/handback/<IDR>-r<N>/", ("trigger", "**/.review-runner-*")),
        ("designs/<ROW>/design.md", ("trigger", "**/*guard*/**")),
        # Suffixes.
        ("scripts/merge-pr.sh:12", ("trigger", "scripts/merge-pr.sh")),
        ("scripts/merge-pr.sh:12-20", ("trigger", "scripts/merge-pr.sh")),
        ("scripts/tests/test_x.py::test_y", ("path",)),
        ("skills/orchestrate/review_split.py::Split::run", ("trigger", "skills/orchestrate/review_split.py")),
        ("owner/repo#123", ("path",)),
        ("owner/repo#<N>", ("path",)),
        # A trailing `…` is stripped like `.`.
        ("docs/notes.md…", ("path",)),
        # Assignments: the value is the token.
        ("x=scripts/merge-pr.sh", ("trigger", "scripts/merge-pr.sh")),
        ("HARNESS_ROOT=/nonexistent/foundry", ("path",)),
        ("--out=/tmp/brief.md", ("path",)),
        # Emphasis.
        ("~~docs/x.md~~", ("path",)),
        ("~~scripts/review~~", ("trigger", "scripts/review")),
        # URLs, issue references and a bare separator name no repo file.
        ("https://github.com/o/r/pull/1258", ("word",)),
        ("git@github.com:acme/app.git", ("word",)),
        ("https://github.com/o/r/", ("word",)),
        # A bare host has no path; a one-segment path that names no trigger file.
        ("https://github.com", ("word",)),
        ("https://github.com/", ("word",)),
        ("https://example.com/about", ("word",)),
        ("#894/#935", ("word",)),
        ("/", ("word",)),
        ("~/", ("word",)),
    ],
)
def test_accepted_forms(piece: str, expected: tuple[str, ...]) -> None:
    text = f"see {piece} here"
    assert outcome(piece) == expected
    assert DB.design_refusal("R1", text + "\n\n" + FULL_BLOCK) is None
    if expected[0] == "trigger":
        assert DB.design_refusal("R1", text) == "design_block_missing: R1"
    else:
        assert DB.design_refusal("R1", text) is None


def test_parse_path_reports_the_parts() -> None:
    token = RP.parse_path("x=~/a/<ROW>/b.py:12")
    assert token == RP.PathToken("x=~/a/<ROW>/b.py:12", ("a", "<ROW>", "b.py"), False, True, ":12")
    token = RP.parse_path("scripts/ci/")
    assert (token.segments, token.directory, token.absolute, token.suffix) == (("scripts", "ci"), True, False, "")
    assert RP.parse_path("scripts/./x") == RP.Refusal("scripts/./x", DOT)


# --- refusals: one per cause of § 3, in order ---------------------------------------


@pytest.mark.parametrize(
    "piece, cause",
    [
        # empty path, or empty segment
        ("x=/", EMPTY_PATH),
        ("scripts//merge-pr.sh", EMPTY_SEGMENT),
        # `.` or `..` segment: two of the four review spellings, and the r4 :865 gap.
        ("scripts/./merge-pr.sh", DOT),
        ("skills/tests/../chart-wave/chart_brief_lint.py", DOT),
        ("scripts/x/../merge-*.sh", DOT),
        ("scripts/x/../merge-pr.*", DOT),
        ("./install.sh", DOT),
        ("docs/../notes.md", DOT),
        # A dot segment is named before a character after it.
        ("scripts/x/../review#pin", DOT),
        # character outside the name set: one of the four review spellings.
        ("scripts/merge-pr.sh#pin", CHAR.format("#")),
        ("scripts/merge-pr.sh#L5", CHAR.format("#")),
        ("scripts/merge-pr.sh?x", CHAR.format("?")),
        ("scripts/[m]erge-pr.sh", CHAR.format("[")),
        ("docs/a=b", CHAR.format("=")),
        ("scripts\\review", CHAR.format("\\")),
        ("scripts％merge-pr.sh", CHAR.format("％")),
        ("scripts／merge-pr.sh", CHAR.format("／")),
        ("scripts/merge​-pr.sh", CHAR.format("​")),
        ("ß=scripts/merge-pr.sh", CHAR.format("ß")),
        # A character is named before a suffix.
        ("x@y/merge-pr.sh:L5", CHAR.format("@")),
        # suffix: one of the four review spellings.
        ("scripts/merge-pr.sh:L5", SUFFIX),
        ("scripts/merge-pr.sh:1:2", SUFFIX),
        ("origin/main:roadmaps/x.md", SUFFIX),
        ("file:acme/app", SUFFIX),
        # URL naming a trigger file, with any number of path segments.
        ("https://github.com/o/r/blob/main/scripts/review", URL.format("scripts/review")),
        ("git@h:merge-pr.sh", URL.format("scripts/merge-pr.sh")),
        ("https://h/loop_chain_guard.py", URL.format("**/*guard*")),
        ("x://scripts/merge-pr.sh", URL.format("scripts/merge-pr.sh")),
    ],
)
def test_refusals(piece: str, cause: str) -> None:
    assert outcome(piece) == ("refuse", cause)
    expected = f"design_path_unparsed: R1 (token '{piece}': {cause})"
    assert DB.design_refusal("R1", f"see {piece} here") == expected
    assert DB.design_refusal("R1", f"see {piece} here\n\n" + FULL_BLOCK) == expected


# --- the crash matrix (design § 6) -----------------------------------------------------


@pytest.mark.parametrize("text", ["", "   \n\t  ", '""'])
def test_c01_empty_text_has_no_pieces(text: str) -> None:
    result = scan(text)
    assert (result.triggers, result.refusals, result.paths) == ([], [], [])
    assert DB.design_refusal("R1", text) is None
    assert DB.design_refusal("R1", table_rows=[["R1", text, ""]], contract_text=text) is None


@pytest.mark.parametrize(
    "piece, expected",
    [
        ("scripts/merge​-pr.sh", ("refuse", CHAR.format("​"))),
        ("scripts／merge-pr.sh", ("refuse", CHAR.format("／"))),
        ("Scripts/Merge-PR.SH", ("trigger", "scripts/merge-pr.sh")),
        # § 3: a bare piece with a `.` and a non-ASCII character is suspect
        # (§ 6 lists it as a word; § 3's suspect rule governs).
        ("café.md", ("refuse", CHAR.format("é"))),
        ("café", ("word",)),
    ],
)
def test_c02_unicode(piece: str, expected: tuple[str, ...]) -> None:
    assert outcome(piece) == expected


@pytest.mark.parametrize(
    "text", ["`scripts/merge-pr.sh`", '"scripts/merge-pr.sh"', "“scripts/merge-pr.sh”", "‘scripts/merge-pr.sh’", "'scripts/merge-pr.sh'", "**scripts/merge-pr.sh**"]
)
def test_c03_quoted_tokens_trigger(text: str) -> None:
    result = scan(f"see {text} here")
    assert result.refusals == []
    assert [pattern for _, pattern in result.triggers] == ["scripts/merge-pr.sh"]


def test_c04_long_pieces_parse_in_linear_time() -> None:
    long_segment = "scripts/" + "a" * 5000 + ".py"
    many = "a/" * 2000 + "x"
    started = time.perf_counter()
    assert outcome(long_segment) == ("path",)
    assert outcome(many) == ("path",)
    assert outcome(many + "/") == ("trigger", "**/.review-runner-*")
    assert RP.overlap(["**", "*guard*", "**"], ["a"] * 2000 + ["**"]) is True
    assert RP.overlap(["scripts", "ci", "**"], ["a"] * 2000) is False
    assert time.perf_counter() - started < 2.0


def test_c05_bold_after_a_period_is_nothing() -> None:
    assert RP.pieces("(MC-1).**") == ["MC-1"]
    result = scan("**full** (MC-1).** Probe: none.")
    assert (result.triggers, result.refusals, result.paths) == ([], [], [])


@pytest.mark.parametrize(
    "piece, cause",
    [
        ("scripts/merge-pr.sh:L5", SUFFIX),
        ("scripts/merge-pr.sh#pin", CHAR.format("#")),
        ("skills/tests/../chart-wave/chart_brief_lint.py", DOT),
        ("scripts/./merge-pr.sh", DOT),
    ],
)
def test_c06_the_four_review_spellings_refuse_by_cause(piece: str, cause: str) -> None:
    assert outcome(piece) == ("refuse", cause)


@pytest.mark.parametrize(
    "piece, pattern",
    [
        ("x=scripts/merge-pr.sh", "scripts/merge-pr.sh"),
        ("$HOME/.claude/settings.json", "**/.claude/settings.json"),
        ("~/x/scripts/merge-pr.sh", "scripts/merge-pr.sh"),
        ("scripts/merge-pr.sh:12", "scripts/merge-pr.sh"),
    ],
)
def test_c07_assign_variable_root_suffix_trigger(piece: str, pattern: str) -> None:
    assert outcome(piece) == ("trigger", pattern)


@pytest.mark.parametrize(
    "piece, pattern",
    [
        ("scripts/<x>", "scripts/review"),
        ("scripts/merge-pr<x>.sh", "scripts/merge-pr.sh"),
        # § 4: the wildcard read decides when the strict read finds nothing
        # (§ 6 C8 says "no trigger"; § 4 governs).
        ("designs/<ROW>/design.md", "**/*guard*/**"),
    ],
)
def test_c08_placeholders_are_wildcards(piece: str, pattern: str) -> None:
    assert outcome(piece) == ("trigger", pattern)


@pytest.mark.parametrize("piece", ["<scratch>/handback/<ID>-r<N>/", "docs/"])
def test_c09_a_directory_could_hold_a_trigger_file(piece: str) -> None:
    assert outcome(piece)[0] == "trigger"


def test_c10_directory_and_glob_tokens_report_the_exact_pattern() -> None:
    assert outcome("hooks/") == ("trigger", "hooks/**")
    assert outcome("scripts/merge-pr.sh/") == ("trigger", "scripts/merge-pr.sh")
    assert outcome("skills/**")[0] == "trigger"
    assert outcome("roadmaps/*.md")[0] == "trigger"
    # The directory itself is tried before anything under it.
    patterns = ("scripts/merge-pr.sh/x.py", "scripts/merge-pr.sh")
    assert outcome("scripts/merge-pr.sh/", patterns) == ("trigger", "scripts/merge-pr.sh")


def test_c11_bare_tokens_match_last_segments_only() -> None:
    assert outcome("merge-pr.sh") == ("trigger", "scripts/merge-pr.sh")
    assert outcome("loop_chain_guard.py") == ("trigger", "**/*guard*")
    assert outcome("*.md")[0] == "trigger"
    # A bare name is never "under" a pattern ending in `**`.
    assert outcome("my-merge-pr.sh") == ("path",)
    assert outcome("merge-pr.sh.bak") == ("path",)
    assert outcome("x.py") == ("word",)


@pytest.mark.parametrize(
    "piece, expected",
    [
        ("tests/skills/x_lint.py", ("trigger", "skills/**/*lint*.py")),
        ("skills/tests/x_lint.py", ("path",)),
        ("tests/x_lint.py", ("path",)),
    ],
)
def test_c12_the_tests_exclusion_binds_the_rules_own_globstar(piece: str, expected: tuple[str, ...]) -> None:
    assert outcome(piece) == expected


def test_c13_urls() -> None:
    assert outcome("https://github.com/o/r/blob/main/scripts/review") == (
        "refuse",
        URL.format("scripts/review"),
    )
    assert outcome("https://github.com/o/r/pull/1") == ("word",)


@pytest.mark.parametrize(
    "piece, expected",
    [
        ("review", ("word",)),
        ("CODEOWNERS", ("word",)),
        ("e.g.", ("word",)),
        ("and/or", ("path",)),
        ("2026/11/03", ("path",)),
        ("MC-2/MC-3", ("path",)),
    ],
)
def test_c14_words_and_plain_paths(piece: str, expected: tuple[str, ...]) -> None:
    assert outcome(piece) == expected


def test_c15_unreadable_inputs_raise(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("GUARD_PATTERNS = ()\ndef pattern_match(a, b):\n    return False\n", encoding="utf-8")
    monkeypatch.setattr(DB, "REVIEW_RECEIPTS_PATH", bad)
    DB._review_receipts.cache_clear()
    try:
        with pytest.raises(DB.DesignBlockError, match="GUARD_PATTERNS unreadable"):
            DB.design_refusal("R1", "docs/notes.md")
    finally:
        monkeypatch.undo()
        DB._review_receipts.cache_clear()
    monkeypatch.setattr(DB, "ROW_PATHS_PATH", tmp_path / "missing.py")
    DB._row_paths.cache_clear()
    try:
        with pytest.raises(DB.DesignBlockError, match="cannot load"):
            DB.design_refusal("R1", "docs/notes.md")
    finally:
        monkeypatch.undo()
        DB._row_paths.cache_clear()


@pytest.mark.parametrize(
    "piece, pattern",
    [
        ("orchestrate/SKILL.md:571-640", "skills/orchestrate/SKILL.md"),
        ("references/reviewed-patch.md", "skills/orchestrate/references/reviewed-patch.md"),
        ("ci/check.sh", "scripts/ci/**"),
    ],
)
def test_c16_tail_paths_trigger(piece: str, pattern: str) -> None:
    assert outcome(piece) == ("trigger", pattern)


def test_c16_a_changed_directory_does_not_trigger() -> None:
    assert outcome("x-scripts/merge-pr.sh") == ("path",)
    assert outcome("docs/SKILL.md") == ("path",)
    # A tail of only `**` names nothing.
    assert outcome("~/notes.md") == ("path",)


@pytest.mark.parametrize(
    "piece, char",
    [
        ("scripts\\review", "\\"),
        ("scripts／review", "／"),
        ("merge‑pr.sh", "‑"),
        ("merge–pr.sh", "–"),
        # `;` is a delimiter, so the piece is `scripts&#47`: suspect by `&#` alone.
        ("scripts&#47", "&"),
    ],
)
def test_c17_lookalikes_refuse_on_the_character(piece: str, char: str) -> None:
    assert outcome(piece) == ("refuse", CHAR.format(char))


@pytest.mark.parametrize(
    "piece, pattern",
    [
        ("_scripts/review_.", "scripts/review"),
        ("~~merge-pr.sh~~", "scripts/merge-pr.sh"),
        ("**scripts/review**:", "scripts/review"),
        # Emphasis and punctuation interleaved: only a fixed point reads these.
        ("_scripts/review._", "scripts/review"),
        ("*_scripts/review_*.", "scripts/review"),
    ],
)
def test_c18_emphasis_is_stripped_to_a_fixed_point(piece: str, pattern: str) -> None:
    result = scan(f"see {piece} here")
    assert result.refusals == []
    assert [found for _, found in result.triggers] == [pattern]


@pytest.mark.parametrize(
    "piece, expected",
    [
        ("vscode://file/Users/x/scripts/merge-pr.sh:42", ("refuse", URL.format("scripts/merge-pr.sh"))),
        ("https://github.com/o/r/blob/main/scripts%2Fmerge-pr.sh", ("refuse", URL.format("scripts/merge-pr.sh"))),
        ("https://github.com/o/r/blob/main/scripts/%72eview", ("refuse", URL.format("scripts/review"))),
        ("https://github.com/o/r/blob/main/scripts/%2e%2e/review", ("refuse", DOT)),
        ("https://github.com/o/r/", ("word",)),
    ],
)
def test_c19_urls_are_decoded_before_they_are_read(piece: str, expected: tuple[str, ...]) -> None:
    assert outcome(piece) == expected


@pytest.mark.parametrize(
    "piece, cause",
    [
        ("scripts/[m]erge-pr.sh", CHAR.format("[")),
        ("scripts/..", DOT),
        ("scripts/.", DOT),
        ("scripts/merge-pr.sh:12::t", SUFFIX),
        ("scripts/merge-pr.sh:12#3", SUFFIX),
    ],
)
def test_c20_brackets_terminal_dots_and_stacked_suffixes(piece: str, cause: str) -> None:
    assert outcome(piece) == ("refuse", cause)


# --- end to end: both callers refuse before any brief renders -----------------------

REVIEW_SPELLINGS = [
    ("scripts/merge-pr.sh:L5", SUFFIX),
    ("scripts/merge-pr.sh#pin", CHAR.format("#")),
    ("skills/tests/../chart-wave/chart_brief_lint.py", DOT),
    ("scripts/./merge-pr.sh", DOT),
]


@pytest.mark.parametrize("piece, cause", REVIEW_SPELLINGS)
def test_at_chart_refuses_each_review_spelling(tmp_path: Path, piece: str, cause: str) -> None:
    body = tmp_path / "body.md"
    body.write_text(
        "**EO10**\ncontract: v3\nINTENT: MECHANICAL\nORIGIN: AI-inferred(internal refactor)\n"
        "GOAL: RELIABILITY — x\nOUTCOME: normalize helper signatures\n"
        "QUESTIONS: none\nDECISIONS: none yet\n\n"
        f"Collision group: {piece}\n\n" + FULL_BLOCK + "\nDESIGN-TIER: 2\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(LINT), "--body-file", str(body), "--row", "EO10"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert f"EO10: refused: design_path_unparsed: EO10 (token '{piece}': {cause})" in proc.stderr
    assert "chart contract lint: OK" not in proc.stdout


@pytest.mark.parametrize("piece, cause", REVIEW_SPELLINGS)
def test_builder_brief_refuses_each_review_spelling(tmp_path: Path, piece: str, cause: str) -> None:
    row_lines = tmp_path / "row_lines.txt"
    row_lines.write_text(f"Collision group: {piece}, docs/notes.md.\n\n" + FULL_BLOCK, encoding="utf-8")
    out = tmp_path / "brief.md"
    proc = subprocess.run(
        [
            sys.executable, str(BRIEF),
            "--row", "L8", "--round", "1", "--repo", "owner/repo", "--wt", "/path/to/wt",
            "--branch", "feature-branch",
            "--handback", str(tmp_path / "handback" / "L8-r1" / "handback-L8.md"),
            "--scratch", str(tmp_path), "--row-lines", str(row_lines), "--harness", "claude",
            "--out", str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert f"mk-builder-brief: design_path_unparsed: L8 (token '{piece}': {cause})" in proc.stderr
    assert not out.exists()
