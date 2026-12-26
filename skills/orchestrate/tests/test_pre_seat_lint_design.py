"""The DESIGN: block rule (design_block.py) and its chart-time lint wiring."""

from __future__ import annotations

import hashlib
import importlib.util
import itertools
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "skills" / "orchestrate" / "pre_seat_lint.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


DB = _load("design_block_under_test", ROOT / "skills" / "orchestrate" / "design_block.py")
LINT = _load("pre_seat_lint_design_under_test", SCRIPT)
RECEIPTS = _load("design_test_review_receipts", ROOT / "scripts" / "review_receipts.py")
RP = _load("design_test_row_paths", ROOT / "skills" / "orchestrate" / "row_paths.py")

CHAR = "character {!r} outside [A-Za-z0-9._*-] (a glob is * or ** only)"
DOT = "`.` or `..` segment (write the path from the repo root)"
SUFFIX = "suffix: only :N, :N-M, ::name or #N after the path"
URL = "URL names a trigger file ({}); write the repo path beside it"


def _unparsed(piece: str, cause: str, row: str = "R1") -> str:
    return f"design_path_unparsed: {row} (token '{piece}': {cause})"

FULL_BLOCK = (
    "DESIGN:\n"
    "- Invariant: a merge never lands without both receipts on the head.\n"
    "- Observable inputs: the two receipt files and the head sha.\n"
    "- Grammar: a 40-hex head sha and one receipt per family.\n"
    "- Fail-closed default: a missing or stale receipt refuses the merge.\n"
)
TRIGGER_ROW = "Collision group: scripts/merge-pr.sh and its tests.\n\n"


def _without(part: str) -> str:
    return "".join(
        line + "\n"
        for line in FULL_BLOCK.splitlines()
        if not line.lower().startswith(f"- {part}:")
    )


# --- the ticket's proof ---------------------------------------------------


def test_merge_pr_row_without_design_is_refused() -> None:
    assert DB.design_refusal("R1", TRIGGER_ROW + "Tests: the usual.\n") == "design_block_missing: R1"


def test_merge_pr_row_with_all_four_parts_passes() -> None:
    assert DB.design_refusal("R1", TRIGGER_ROW + FULL_BLOCK) is None


def test_three_part_row_without_fail_closed_default_is_refused() -> None:
    assert DB.design_refusal("R1", TRIGGER_ROW + _without("fail-closed default")) == (
        "design_block_incomplete: fail-closed default (absent)"
    )


def test_non_trigger_row_needs_nothing() -> None:
    assert DB.design_refusal("R1", "Collision group: docs/notes.md, README.md.\n") is None
    # Not even a malformed block is read on a row outside the trigger set.
    assert DB.design_refusal("R1", "Collision group: docs/notes.md\nDESIGN:\n") is None


# --- near misses ----------------------------------------------------------


@pytest.mark.parametrize("part", ["invariant", "observable inputs", "grammar", "fail-closed default"])
def test_each_missing_part_is_refused_by_name(part: str) -> None:
    assert DB.design_refusal("R1", TRIGGER_ROW + _without(part)) == (
        f"design_block_incomplete: {part} (absent)"
    )


@pytest.mark.parametrize("part", ["Invariant", "Observable inputs", "Grammar", "Fail-closed default"])
@pytest.mark.parametrize("empty", ["", "   ", " ** ", " `` ", " __ "])
def test_each_empty_value_is_refused_by_name(part: str, empty: str) -> None:
    lines = []
    for line in FULL_BLOCK.splitlines():
        if line.startswith(f"- {part}:"):
            line = f"- {part}:{empty}"
        lines.append(line)
    assert DB.design_refusal("R1", TRIGGER_ROW + "\n".join(lines)) == (
        f"design_block_incomplete: {part.lower()} (empty value)"
    )


@pytest.mark.parametrize(
    "wrong, part, label",
    [
        ("- Invarient:", "invariant", "invarient"),
        ("- Inputs:", "observable inputs", "inputs"),
        ("- Observable-inputs:", "observable inputs", "observable-inputs"),
        ("- Grammer:", "grammar", "grammer"),
        ("- Fail-closed:", "fail-closed default", "fail-closed"),
        ("- Fail closed default:", "fail-closed default", "fail closed default"),
    ],
)
def test_misspelled_label_is_refused(wrong: str, part: str, label: str) -> None:
    """A misspelled bullet label inside the block, before its four parts are
    named, is an unknown part (DESIGN-BLOCK-UNKNOWN-PART1); without its bullet
    it is a line with another label and ends the block, so the part is absent."""
    right = {
        "invariant": "- Invariant:",
        "observable inputs": "- Observable inputs:",
        "grammar": "- Grammar:",
        "fail-closed default": "- Fail-closed default:",
    }[part]
    text = TRIGGER_ROW + FULL_BLOCK.replace(right, wrong)
    assert DB.design_refusal("R1", text) == unknown_part(label)
    text = TRIGGER_ROW + FULL_BLOCK.replace(right, wrong[2:])
    assert DB.design_refusal("R1", text) == f"design_block_incomplete: {part} (absent)"


def test_label_outside_the_block_does_not_count() -> None:
    block = FULL_BLOCK.replace(
        "- Fail-closed default:", "\n- Fail-closed default:"
    )
    assert DB.design_refusal("R1", TRIGGER_ROW + block) == (
        "design_block_incomplete: fail-closed default (absent)"
    )
    # A part line before the opener is outside the block too.
    moved = "- Invariant: x\n" + _without("invariant")
    assert DB.design_refusal("R1", TRIGGER_ROW + moved) == (
        "design_block_incomplete: invariant (absent)"
    )


def test_other_label_ends_the_block() -> None:
    block = FULL_BLOCK.replace("- Grammar:", "Tests: x\n- Grammar:")
    assert DB.design_refusal("R1", TRIGGER_ROW + block) == (
        "design_block_incomplete: grammar (absent)"
    )


def test_unlabelled_part_line_ends_the_block() -> None:
    block = FULL_BLOCK.replace("- Grammar: a", "- Grammar a")
    assert DB.design_refusal("R1", TRIGGER_ROW + block) == (
        "design_block_incomplete: grammar (absent)"
    )


def test_design_opener_with_no_parts_is_refused() -> None:
    assert DB.design_refusal("R1", TRIGGER_ROW + "DESIGN:\n") == (
        "design_block_incomplete: invariant (absent)"
    )
    assert DB.design_refusal("R1", TRIGGER_ROW + "DESIGN:\n\nTests: x\n") == (
        "design_block_incomplete: invariant (absent)"
    )


def test_part_named_twice_is_refused() -> None:
    block = FULL_BLOCK + "- grammar: a second grammar.\n"
    assert DB.design_refusal("R1", TRIGGER_ROW + block) == (
        "design_block_incomplete: grammar (named twice)"
    )


def test_two_different_design_blocks_are_refused() -> None:
    other = FULL_BLOCK.replace("both receipts", "one receipt")
    assert DB.design_refusal("R1", TRIGGER_ROW + FULL_BLOCK + "\n" + other) == (
        "design_block_incomplete: invariant (more than one DESIGN: block)"
    )


def test_one_clause_inline_form_is_not_an_opener() -> None:
    inline = (
        "DESIGN: invariant: a; observable inputs: b; grammar: c; "
        "fail-closed default: d.\n"
    )
    assert DB.design_refusal("R1", TRIGGER_ROW + inline) == "design_block_missing: R1"


@pytest.mark.parametrize("opener", ["design:", "Design:", "DESIGN", "`DESIGN:`", "DESIGN: x"])
def test_opener_near_misses_are_missing(opener: str) -> None:
    text = TRIGGER_ROW + FULL_BLOCK.replace("DESIGN:\n", opener + "\n")
    assert DB.design_refusal("R1", text) == "design_block_missing: R1"


# --- accepted forms -------------------------------------------------------


@pytest.mark.parametrize(
    "opener", ["DESIGN:", "- DESIGN:", "* DESIGN:", "+ DESIGN:", "**DESIGN:**", "- **DESIGN**:", "  DESIGN:  "]
)
def test_opener_forms(opener: str) -> None:
    text = TRIGGER_ROW + FULL_BLOCK.replace("DESIGN:\n", opener + "\n")
    assert DB.design_refusal("R1", text) is None


def test_label_forms_and_case() -> None:
    block = (
        "**DESIGN:**\n"
        "**Invariant:** a\n"
        "* **Observable   Inputs**: b\n"
        "GRAMMAR: c\n"
        "+ fail-closed DEFAULT: d\n"
    )
    assert DB.design_refusal("R1", TRIGGER_ROW + block) is None


def test_block_inside_a_table_cell_with_br() -> None:
    cells = [
        "EO10",
        "**Merge helper** in `scripts/merge-pr.sh`",
        "opus",
        "S",
        "audit",
        "**full** (MC-3). Probe: none.<br>DESIGN:<br>- Invariant: a<br/>- Observable inputs: b"
        "<BR />- Grammar: c<br>- Fail-closed default: d<br> TAG: BAU - why",
    ]
    assert DB.design_refusal("EO10", table_rows=[cells]) is None
    cells[5] = cells[5].replace("<BR />- Grammar: c", "")
    assert DB.design_refusal("EO10", table_rows=[cells]) == (
        "design_block_incomplete: grammar (absent)"
    )


def test_the_style_of_this_rows_own_brief_passes() -> None:
    text = (
        "Collision group (files this row may change): skills/orchestrate/pre_seat_lint.py,\n"
        "scripts/mk-builder-brief.py. Do NOT edit scripts/review, scripts/merge-pr.sh.\n\n"
        "DESIGN:\n"
        "- Invariant: a row naming a trigger file never reaches a builder brief without the block.\n"
        "- Observable inputs: the row's text only.\n"
        "- Grammar: stated exactly in code and docs.\n"
        "- Fail-closed default: an unparseable block refuses.\n\n"
        "Tests: every near miss refuses.\n"
    )
    assert DB.design_refusal("ROW", text) is None
    assert DB.design_refusal("ROW", text.replace("DESIGN:\n", "")) == "design_block_missing: ROW"


# --- trigger set ----------------------------------------------------------


def test_trigger_set_reuses_guard_patterns_then_parser_checker_launch() -> None:
    patterns = DB.trigger_patterns()
    guard = RECEIPTS.GUARD_PATTERNS
    assert patterns[: len(guard)] == guard
    assert patterns[len(guard) :] == DB.PARSER_PATTERNS + DB.CHECKER_PATTERNS + DB.LAUNCH_PATTERNS
    assert DB.DESIGN_PARTS == ("invariant", "observable inputs", "grammar", "fail-closed default")


# --- registered names (the design-triggers.d folder) ------------------------
# These tests name no file another layer owns: each layer pins its own
# registration in its own tests. The scratch registrations below name
# made-up paths.

# The loop's own parser names, held in design_block.py.
CODE_PARSER_NAMES = (
    "scripts/review_receipts.py",
    "scripts/review",
    "skills/_lib/packet_writer*",
    "skills/orchestrate/review_split.py",
    "skills/orchestrate/review_summary.py",
    "skills/_lib/sot_rows.py",
    "skills/_lib/contract_grammar.py",
)


def test_code_held_parser_names_are_exact_and_follow_the_registered_names() -> None:
    assert DB.CODE_PARSER_PATTERNS == CODE_PARSER_NAMES
    assert DB.PARSER_PATTERNS == DB.REGISTERED_PARSER_PATTERNS + CODE_PARSER_NAMES
    assert DB.LAUNCH_PATTERNS == DB.REGISTERED_LAUNCH_PATTERNS
    assert type(DB.PARSER_PATTERNS) is tuple and type(DB.LAUNCH_PATTERNS) is tuple
    assert DB.DESIGN_TRIGGERS_DIR == ROOT / "skills" / "orchestrate" / "design-triggers.d"
    assert DB.SEATS_SKILL_DIR.parent == ROOT / "skills"


def test_design_block_names_no_registered_file() -> None:
    """design_block.py's source holds no registered name, no registered file's
    last segment and no registration file's name: those reach it only through
    the folder."""
    source = (ROOT / "skills" / "orchestrate" / "design_block.py").read_text(encoding="utf-8")
    registered = DB.REGISTERED_PARSER_PATTERNS + DB.REGISTERED_LAUNCH_PATTERNS
    files = [path.name for path in DB.DESIGN_TRIGGERS_DIR.iterdir() if not path.name.startswith(".")]
    assert registered and files
    for name in registered:
        assert name not in source, name
        assert name.rsplit("/", 1)[-1] not in source, name
    for name in files:
        assert name not in source, name


def test_module_docstring_states_the_presence_rule() -> None:
    doc = " ".join((DB.__doc__ or "").split())
    assert "The signal is the seats skill FOLDER, `skills/launch-seat` beside this skill" in doc
    assert "the import refuses `design_triggers_unregistered`" in doc
    assert "A loop-only tree that still has the seats skill folder therefore refuses." in doc
    assert "the module loads with `CODE_PARSER_PATTERNS` only and an empty `LAUNCH_PATTERNS`" in doc


_SCRATCH_LOADS = itertools.count()
MADE_UP = {"parser": ["skills/made-up/parse_a.py"], "launch": ["scripts/made-up-start.sh"]}


def _registration(drop: str | None = None, **change: object) -> bytes:
    document: dict[str, object] = {"version": 1, **MADE_UP}
    if drop is not None:
        del document[drop]
    document.update(change)
    return json.dumps(document).encode("utf-8")


def _copy_guard_inputs(source: Path, tree: Path) -> None:
    """Give `tree` the guard pattern inputs `source` has: guard-paths.json and,
    only when `source` has one, the whole guard-paths.d folder. Links stay
    links, and an absent folder stays absent, so the reader accepts or refuses
    the copy as it would the source."""
    (tree / "guard-paths.json").write_bytes((source / "guard-paths.json").read_bytes())
    if (source / "guard-paths.d").is_dir():
        shutil.copytree(source / "guard-paths.d", tree / "guard-paths.d", symlinks=True)


def _scratch_module(
    tmp_path: Path,
    registrations: dict[str, bytes] | None,
    *,
    seats_folder: bool = False,
    guard_source: Path = ROOT,
) -> Path:
    """A copy of design_block.py at skills/orchestrate in a scratch tree, with
    the files it loads after import (row_paths.py, the receipts module and the
    guard pattern inputs of `guard_source`), `registrations` (file name ->
    bytes) in its design-triggers.d (None: no folder) and, when `seats_folder`,
    the seats skill folder beside the skill."""
    orchestrate = tmp_path / "skills" / "orchestrate"
    orchestrate.mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    for rel in (
        "skills/orchestrate/design_block.py",
        "skills/orchestrate/row_paths.py",
        "scripts/review_receipts.py",
    ):
        (tmp_path / rel).write_bytes((ROOT / rel).read_bytes())
    _copy_guard_inputs(guard_source, tmp_path)
    module = orchestrate / "design_block.py"
    if seats_folder:
        (orchestrate.parent / DB.SEATS_SKILL_DIR.name).mkdir()
    if registrations is not None:
        folder = orchestrate / "design-triggers.d"
        folder.mkdir()
        for name, data in registrations.items():
            (folder / name).write_bytes(data)
    return module


def _load_scratch(module: Path):
    name = f"design_block_registration_scratch_{next(_SCRATCH_LOADS)}"
    try:
        return _load(name, module)
    finally:
        sys.modules.pop(name, None)


def _refusal(module: Path) -> str:
    with pytest.raises(Exception) as caught:
        _load_scratch(module)
    assert type(caught.value).__name__ == "DesignBlockError", repr(caught.value)
    return str(caught.value)


def _folder(module: Path) -> Path:
    return module.resolve().parent / "design-triggers.d"


@pytest.mark.parametrize("with_folder", [False, True], ids=["no-folder", "folder"])
def test_the_scratch_tree_holds_the_guard_inputs_of_its_source(tmp_path: Path, with_folder: bool) -> None:
    """Both source shapes, over made-up bytes: the copy never reads them."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "guard-paths.json").write_bytes(b"made-up table")
    expected: dict[str, object] = {"guard-paths.json": b"made-up table"}
    if with_folder:
        folder = source / "guard-paths.d"
        (folder / "nested").mkdir(parents=True)
        (folder / ".keep").write_bytes(b"")
        (folder / "a.json").write_bytes(b"made-up part")
        (folder / "nested" / "b.txt").write_bytes(b"made-up nested file")
        (folder / "link.json").symlink_to("a.json")
        expected |= {
            "guard-paths.d": "folder",
            "guard-paths.d/.keep": b"",
            "guard-paths.d/a.json": b"made-up part",
            "guard-paths.d/link.json": "link to a.json",
            "guard-paths.d/nested": "folder",
            "guard-paths.d/nested/b.txt": b"made-up nested file",
        }
    tree = tmp_path / "tree"
    _scratch_module(tree, None, guard_source=source)
    held: dict[str, object] = {}
    for path in tree.rglob("*"):
        rel = path.relative_to(tree).as_posix()
        if rel.startswith("guard-paths"):
            if path.is_symlink():
                held[rel] = f"link to {os.readlink(path)}"
            else:
                held[rel] = "folder" if path.is_dir() else path.read_bytes()
    assert held == expected


def test_registered_names_come_first_in_file_name_order(tmp_path: Path) -> None:
    db = _load_scratch(
        _scratch_module(
            tmp_path,
            {
                "b.json": _registration(parser=["skills/made-up/b.py"], launch=["scripts/made-up-b.sh"]),
                "a.json": _registration(
                    parser=["skills/made-up/a1.py", "skills/made-up/a2.py"], launch=["scripts/made-up-a.sh"]
                ),
                ".hidden.json": b"not json at all",
                ".DS_Store": b"\x00\x01",
            },
        )
    )
    assert db.REGISTERED_PARSER_PATTERNS == ("skills/made-up/a1.py", "skills/made-up/a2.py", "skills/made-up/b.py")
    assert db.PARSER_PATTERNS == db.REGISTERED_PARSER_PATTERNS + CODE_PARSER_NAMES
    assert db.LAUNCH_PATTERNS == ("scripts/made-up-a.sh", "scripts/made-up-b.sh")
    assert db.DESIGN_TRIGGERS_DIR == _folder(tmp_path / "skills" / "orchestrate" / "design_block.py")


def test_a_bare_name_reports_the_registered_name_before_a_code_held_glob(tmp_path: Path) -> None:
    """The matcher takes the first pattern whose last segment matches: a registered
    exact name must come before the loop's `skills/_lib/packet_writer*` glob."""
    db = _load_scratch(
        _scratch_module(tmp_path, {"x.json": _registration(parser=["skills/made-up/packet_writer_x.py"])})
    )
    assert db.token_triggers("packet_writer_x.py", db.PARSER_PATTERNS) == "skills/made-up/packet_writer_x.py"
    assert db.token_triggers("packet_writer_y.py", db.PARSER_PATTERNS) == "skills/_lib/packet_writer*"


# --- presence: the seats skill folder ---------------------------------------


@pytest.mark.parametrize(
    "registrations",
    [None, {}, {".keep": b"", ".x.json": b"{}"}],
    ids=["no-folder", "empty-folder", "only-dot-entries"],
)
def test_seats_folder_present_and_unregistered_refuses(
    tmp_path: Path, registrations: dict[str, bytes] | None
) -> None:
    module = _scratch_module(tmp_path, registrations, seats_folder=True)
    reason = _refusal(module)
    assert reason.startswith(f"design_triggers_unregistered: {_folder(module)}: the seats skill folder "), reason


def test_seats_path_that_is_a_file_counts_as_present(tmp_path: Path) -> None:
    module = _scratch_module(tmp_path, None)
    (module.parent.parent / DB.SEATS_SKILL_DIR.name).write_text("", encoding="utf-8")
    assert _refusal(module).startswith("design_triggers_unregistered: "), module


@pytest.mark.parametrize("registrations", [None, {}], ids=["no-folder", "empty-folder"])
def test_seats_folder_absent_and_unregistered_loads_the_code_held_names(
    tmp_path: Path, registrations: dict[str, bytes] | None
) -> None:
    db = _load_scratch(_scratch_module(tmp_path, registrations))
    assert db.REGISTERED_PARSER_PATTERNS == ()
    assert db.PARSER_PATTERNS == CODE_PARSER_NAMES
    assert db.LAUNCH_PATTERNS == ()
    assert db.trigger_patterns()[-len(db.CHECKER_PATTERNS) :] == db.CHECKER_PATTERNS


def test_seats_folder_present_and_registered_loads(tmp_path: Path) -> None:
    db = _load_scratch(_scratch_module(tmp_path, {"x.json": _registration()}, seats_folder=True))
    assert db.REGISTERED_PARSER_PATTERNS == tuple(MADE_UP["parser"])
    assert db.LAUNCH_PATTERNS == tuple(MADE_UP["launch"])


# --- one refusal per loader branch ------------------------------------------

DUPLICATE_KEY = (
    b'{"version": 1, "parser": ["skills/made-up/p.py"], "parser": ["skills/made-up/p.py"],'
    b' "launch": ["scripts/made-up-start.sh"]}'
)
FILE_REFUSALS = [
    ("not-utf8", b'{"version": 1, "parser": ["\xff"]}', "design_triggers_not_utf8", ""),
    ("not-json", b"{", "design_triggers_not_json", ""),
    ("not-an-object", b"[]", "design_triggers_type_invalid", "expected exactly version, parser and launch"),
    ("key-absent", _registration(drop="launch"), "design_triggers_type_invalid", "expected exactly"),
    ("key-extra", _registration(checker=["scripts/x.py"]), "design_triggers_type_invalid", "expected exactly"),
    ("key-twice", DUPLICATE_KEY, "design_triggers_type_invalid", "duplicate key 'parser'"),
    ("version-string", _registration(version="1"), "design_triggers_version_invalid", ""),
    ("version-bool", _registration(version=True), "design_triggers_version_invalid", ""),
    ("version-float", _registration(version=1.0), "design_triggers_version_invalid", ""),
    ("version-2", _registration(version=2), "design_triggers_version_invalid", ""),
    ("parser-not-list", _registration(parser="skills/made-up/p.py"), "design_triggers_type_invalid", "parser is not a list"),
    ("launch-not-list", _registration(launch=None), "design_triggers_type_invalid", "launch is not a list"),
    ("parser-empty", _registration(parser=[]), "design_triggers_empty", "parser must not be empty"),
    ("launch-empty", _registration(launch=[]), "design_triggers_empty", "launch must not be empty"),
    ("non-string", _registration(parser=["skills/made-up/p.py", 1]), "design_triggers_pattern_type_invalid", "parser 1"),
    ("empty-string", _registration(launch=[""]), "design_triggers_pattern_empty", "launch 0"),
    ("blank-string", _registration(parser=["  "]), "design_triggers_pattern_empty", "parser 0"),
    (
        "duplicate-in-list",
        _registration(parser=["skills/made-up/p.py", "skills/made-up/p.py"]),
        "design_triggers_duplicate",
        "parser 1 'skills/made-up/p.py' repeats x.json parser 0",
    ),
    (
        "duplicate-casefolded",
        _registration(launch=["scripts/made-up-start.sh", "Scripts/Made-Up-Start.sh"]),
        "design_triggers_duplicate",
        "launch 1",
    ),
    (
        "duplicate-across-lists",
        _registration(parser=["scripts/made-up-start.sh"]),
        "design_triggers_duplicate",
        "launch 0 'scripts/made-up-start.sh' repeats x.json parser 0",
    ),
    (
        "duplicate-of-code-held",
        _registration(parser=["skills/made-up/p.py", "SCRIPTS/REVIEW"]),
        "design_triggers_duplicate",
        "parser 1 'SCRIPTS/REVIEW' repeats code-held parser name 'scripts/review'",
    ),
]


@pytest.mark.parametrize(
    "data, name, detail",
    [case[1:] for case in FILE_REFUSALS],
    ids=[case[0] for case in FILE_REFUSALS],
)
@pytest.mark.parametrize("seats_folder", [False, True], ids=["seats-absent", "seats-present"])
def test_a_bad_registration_file_refuses_at_import(
    tmp_path: Path, data: bytes, name: str, detail: str, seats_folder: bool
) -> None:
    """A bad file refuses by name whether or not the seats skill folder is there:
    no refusal leaves a module with a shorter trigger set behind."""
    module = _scratch_module(tmp_path, {"x.json": data}, seats_folder=seats_folder)
    reason = _refusal(module)
    assert reason.startswith(f"{name}: {_folder(module) / 'x.json'}: "), reason
    assert detail in reason, reason


def test_a_name_registered_in_two_files_refuses(tmp_path: Path) -> None:
    module = _scratch_module(
        tmp_path,
        {
            "a.json": _registration(),
            "b.json": _registration(parser=["skills/made-up/other.py"]),
        },
    )
    reason = _refusal(module)
    assert reason == (
        f"design_triggers_duplicate: {_folder(module) / 'b.json'}: launch 0 "
        "'scripts/made-up-start.sh' repeats a.json launch 0"
    )


def test_a_folder_path_that_is_a_file_refuses_unreadable(tmp_path: Path) -> None:
    module = _scratch_module(tmp_path, None)
    (module.parent / "design-triggers.d").write_bytes(_registration())
    assert _refusal(module) == f"design_triggers_unreadable: {_folder(module)}: not a directory"


def test_a_folder_path_that_is_a_symlink_refuses_unreadable(tmp_path: Path) -> None:
    module = _scratch_module(tmp_path, None)
    real = tmp_path / "elsewhere"
    real.mkdir()
    (real / "x.json").write_bytes(_registration())
    (module.parent / "design-triggers.d").symlink_to(real, target_is_directory=True)
    assert _refusal(module) == f"design_triggers_unreadable: {_folder(module)}: not a directory"


def test_an_unlistable_folder_refuses_unreadable(tmp_path: Path) -> None:
    module = _scratch_module(tmp_path, {"x.json": _registration()})
    folder = module.parent / "design-triggers.d"
    folder.chmod(0)
    try:
        reason = _refusal(module)
    finally:
        folder.chmod(0o755)
    assert reason.startswith(f"design_triggers_unreadable: {_folder(module)}: "), reason


def test_an_unreadable_file_refuses_unreadable(tmp_path: Path) -> None:
    module = _scratch_module(tmp_path, {"x.json": _registration()})
    target = module.parent / "design-triggers.d" / "x.json"
    target.chmod(0)
    try:
        reason = _refusal(module)
    finally:
        target.chmod(0o644)
    assert reason.startswith(f"design_triggers_unreadable: {_folder(module) / 'x.json'}: "), reason


@pytest.mark.parametrize("entry", ["notes.txt", "README", "x.JSON", "dir.json", "link.json"])
def test_an_entry_that_is_not_a_regular_json_file_refuses(tmp_path: Path, entry: str) -> None:
    module = _scratch_module(tmp_path, {"good.json": _registration()})
    folder = module.parent / "design-triggers.d"
    if entry == "dir.json":
        (folder / entry).mkdir()
    elif entry == "link.json":
        os.symlink(folder / "good.json", folder / entry)
    else:
        (folder / entry).write_bytes(_registration(parser=["skills/made-up/q.py"], launch=["scripts/made-up-q.sh"]))
    reason = _refusal(module)
    assert reason == (
        f"design_triggers_entry_invalid: {_folder(module) / entry}: "
        "the folder holds only regular files named *.json"
    )


def test_contract_grammar_only_row_without_design_is_refused() -> None:
    """The extracted contract parser still requires a DESIGN block on its own."""
    text = "Collision group: skills/_lib/contract_grammar.py\n"
    assert DB.design_refusal("R1", text) == "design_block_missing: R1"


@pytest.mark.parametrize(
    "token",
    [
        "scripts/merge-pr.sh",
        "`scripts/merge-pr.sh`",
        "**scripts/merge-pr.sh**",
        "scripts/merge-pr.sh.",
        "SCRIPTS/Merge-PR.sh",
        "/Users/someone/code/claude-toolkit/scripts/merge-pr.sh",
        "claude-toolkit/scripts/launch-seat.sh",
        "merge-pr.sh",
        "launch-seat.sh",
        "skills/orchestrate/review_split.py",
        "skills/_lib/sot_rows.py",
        "skills/_lib/packet_writer_v2.py",
        "skills/_lib/sot_write_guard.py",
        "sot_write_guard.py",
        "scripts/lane_result.py",
        "scripts/lane_*.py",
        "lane_*.py",
        "scripts/ci/",
        "scripts/",
        "skills/orchestrate/*.py",
        "[link](scripts/review)",
    ],
)
def test_trigger_tokens(token: str) -> None:
    assert DB.trigger_matches(f"Collision group: {token} here"), token
    assert DB.design_refusal("R1", f"Collision group: {token} here") == "design_block_missing: R1"


def test_a_registered_parser_name_is_a_trigger_token(tmp_path: Path) -> None:
    """A path that only an exact registered name matches, over a made-up name
    registered in a scratch tree."""
    token = "skills/orchestrate/made_up_writer.py"
    db = _load_scratch(_scratch_module(tmp_path, {"x.json": _registration(parser=[token])}))
    text = f"Collision group: {token} here"
    assert db.trigger_matches(text) == [(token, token)], token
    assert db.design_refusal("R1", text) == "design_block_missing: R1"


@pytest.mark.parametrize(
    "token",
    [
        "docs/notes.md",
        "scripts/tests/test_mk_builder_brief.py",
        "skills/orchestrate/tests/test_pre_seat_lint.py",
        "scripts/reviewer-notes.md",
        "review",
        "ledger",
        "e.g.",
        "5.5",
        "https://example.com/a/b",
        "/Users/someone/code/claude-toolkit",
    ],
)
def test_non_trigger_tokens(token: str) -> None:
    assert DB.trigger_matches(f"Collision group: {token} here") == [], token


def test_unreadable_guard_patterns_raise(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(DB, "REVIEW_RECEIPTS_PATH", tmp_path / "missing.py")
    DB._review_receipts.cache_clear()
    try:
        with pytest.raises(DB.DesignBlockError):
            DB.design_refusal("R1", "docs/notes.md")
        bad = tmp_path / "bad.py"
        bad.write_text("GUARD_PATTERNS = ()\ndef pattern_match(a, b):\n    return False\n", encoding="utf-8")
        monkeypatch.setattr(DB, "REVIEW_RECEIPTS_PATH", bad)
        DB._review_receipts.cache_clear()
        with pytest.raises(DB.DesignBlockError, match="GUARD_PATTERNS unreadable"):
            DB.design_refusal("R1", "docs/notes.md")
    finally:
        monkeypatch.undo()
        DB._review_receipts.cache_clear()


@pytest.mark.parametrize("invalid", ["missing", "malformed"])
def test_guard_paths_import_refusal_becomes_design_error(tmp_path: Path, invalid: str) -> None:
    scripts = tmp_path / "kit" / "scripts"
    scripts.mkdir(parents=True)
    path = scripts / "review_receipts.py"
    path.write_bytes((ROOT / "scripts" / path.name).read_bytes())
    policy = scripts.parent / "guard-paths.json"
    if invalid == "malformed":
        policy.write_text("{", encoding="utf-8")
    db = _load("guard_paths_design_block", ROOT / "skills/orchestrate/design_block.py")
    db.REVIEW_RECEIPTS_PATH = path
    reason = "guard_paths_missing" if invalid == "missing" else "guard_paths_not_json"
    for _ in range(2):
        with pytest.raises(db.DesignBlockError, match=reason) as caught:
            db.trigger_patterns()
        assert type(caught.value.__cause__).__name__ == "Refusal"
        assert db._review_receipts.cache_info().currsize == 0
    _copy_guard_inputs(ROOT, policy.parent)
    assert db.trigger_patterns()[:len(RECEIPTS.GUARD_PATTERNS)] == RECEIPTS.GUARD_PATTERNS


# --- pre_seat_lint --at-chart ---------------------------------------------


def test_at_chart_refuses_when_design_block_module_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(LINT, "_DESIGN_BLOCK", None)
    monkeypatch.setattr(LINT, "HERE", tmp_path)
    with pytest.raises(LINT.LintError, match="cannot load"):
        LINT._design_block_module()

HEADER = (
    "| # | Item | Who | Size | Source | Constraints / gate |\n"
    "|---|------|-----|------|--------|--------------------|\n"
)
CONTRACT = (
    "**{row}**\ncontract: v3\nINTENT: MECHANICAL\nORIGIN: AI-inferred(internal refactor)\n"
    "GOAL: RELIABILITY — x\nOUTCOME: normalize helper signatures ⊢ runnable\n"
    "QUESTIONS: none\nDECISIONS: none yet\n"
)
# The tier line follows the block's last part (design_tier.py); tier 2 meets
# any computed floor, so each test keeps exercising the block rule it names.
CELL_BLOCK = (
    "<br>DESIGN:<br>- Invariant: a<br>- Observable inputs: b<br>- Grammar: c"
    "<br>- Fail-closed default: d<br>DESIGN-TIER: 2<br> TAG: BAU - why"
)


def _sot(rows: list[str], contracts: list[str]) -> str:
    body = "\n".join(rows)
    blocks = "\n".join(CONTRACT.format(row=row) for row in contracts)
    return f"# Wave Current\n\n## Queue EO\n\n{HEADER}{body}\n\n{blocks}"




# --- round 3: token grammar (location suffixes, punctuation, near misses) ---


@pytest.mark.parametrize(
    "token",
    [
        "scripts/merge-pr.sh:42",
        "scripts/merge-pr.sh:42-50",
        "scripts/merge-pr.sh:42.",
        "scripts/merge-pr.sh:42:",
        "`scripts/merge-pr.sh:42`",
        "**scripts/merge-pr.sh:42**",
        "merge-pr.sh:12",
        "scripts/merge-pr.sh)",
        "scripts/merge-pr.sh,",
        "scripts/merge-pr.sh.",
        "scripts/merge-pr.sh`",
        # r5: the value of an assignment is the token.
        "x=scripts/merge-pr.sh",
        # r5: a glob that could name the file.
        "scripts/merge-pr.*",
    ],
)
def test_located_and_punctuated_paths_trigger(token: str) -> None:
    text = f"Collision group: {token} here"
    assert [pattern for _, pattern in DB.trigger_matches(text)] == ["scripts/merge-pr.sh"], token
    assert DB.unparsed(text) == []
    assert DB.design_refusal("R1", text) == "design_block_missing: R1"
    assert DB.design_refusal("R1", text + "\n\n" + FULL_BLOCK) is None


@pytest.mark.parametrize(
    "token, piece, cause",
    [
        ("scripts/merge-pr.sh:L5", "scripts/merge-pr.sh:L5", SUFFIX),
        ("scripts/merge-pr.sh#pin", "scripts/merge-pr.sh#pin", CHAR.format("#")),
        ("scripts/merge-pr.sh#L5-9", "scripts/merge-pr.sh#L5-9", CHAR.format("#")),
        ("scripts/merge-pr.sh#l5", "scripts/merge-pr.sh#l5", CHAR.format("#")),
        ("scripts/merge-pr.sh:42x", "scripts/merge-pr.sh:42x", SUFFIX),
        ("scripts/merge-pr.sh:42-", "scripts/merge-pr.sh:42-", SUFFIX),
        ("merge-pr.sh@v2", "merge-pr.sh@v2", CHAR.format("@")),
        ("scripts/merge-pr.sh~", "scripts/merge-pr.sh~", CHAR.format("~")),
        ("**scripts/merge-pr.sh#pin**.", "scripts/merge-pr.sh#pin", CHAR.format("#")),
        ("ß=scripts/merge-pr.sh#pin", "ß=scripts/merge-pr.sh#pin", CHAR.format("ß")),
        # r5: `:N:M`, `#LN`, glued dashes and URLs naming a trigger file are outside the grammar.
        ("scripts/merge-pr.sh:42:7", "scripts/merge-pr.sh:42:7", SUFFIX),
        ("scripts/merge-pr.sh#L5", "scripts/merge-pr.sh#L5", CHAR.format("#")),
        ("scripts/merge-pr.sh#L5-L9", "scripts/merge-pr.sh#L5-L9", CHAR.format("#")),
        ("(scripts/merge-pr.sh#L5-L9)", "scripts/merge-pr.sh#L5-L9", CHAR.format("#")),
        ("scripts/merge-pr.sh—and", "scripts/merge-pr.sh—and", CHAR.format("—")),
        ("scripts/merge-pr.sh–and", "scripts/merge-pr.sh–and", CHAR.format("–")),
        ("and—scripts/merge-pr.sh", "and—scripts/merge-pr.sh", CHAR.format("—")),
        (
            "https://github.com/o/r/blob/main/scripts/merge-pr.sh#L5",
            "https://github.com/o/r/blob/main/scripts/merge-pr.sh#L5",
            URL.format("scripts/merge-pr.sh"),
        ),
        ("foo/merge-pr.sh@v2", "foo/merge-pr.sh@v2", CHAR.format("@")),
        # r5: `./` is a dot segment, refused for every family.
        ("./scripts/merge-pr.sh", "./scripts/merge-pr.sh", DOT),
    ],
)
def test_unparsed_tokens_refuse_even_with_a_block(token: str, piece: str, cause: str) -> None:
    text = f"Collision group: {token} here"
    assert DB.trigger_matches(text) == [], token
    assert DB.unparsed(text) == [(piece, cause)]
    refusal = DB.design_refusal("R1", text + "\n\n" + FULL_BLOCK)
    assert refusal == _unparsed(piece, cause)
    assert DB.design_refusal("R1", text) == refusal


@pytest.mark.parametrize(
    "token",
    [
        "scripts/merge-pr.sh.bak",
        "scripts/merge-pr.sh-old",
        "scripts/review_notes.md",
        "e.g.:",
        "5.5:3",
        # A stretch ending in `/` (`https:/`) names a set, not a glued file.
        "https://github.com/o/r/blob/main/docs/notes.md#discussion_r1x=y:z@w",
    ],
)
def test_other_files_are_not_near_misses(token: str) -> None:
    text = f"Collision group: {token} here"
    assert DB.trigger_matches(text) == []
    assert DB.unparsed(text) == []
    assert DB.design_refusal("R1", text) is None


def test_near_miss_in_every_source() -> None:
    near = "scripts/merge-pr.sh#pin"
    expected = _unparsed(near, CHAR.format("#"))
    cells = ["R1", f"**Fix** {near}", "opus", "S", "a", "Probe: none. TAG: BAU - why"]
    # Row lines, written as a collision-group list.
    assert DB.design_refusal("R1", f"Collision group: docs/a.md, {near}, docs/b.md\n").startswith(expected)
    # A SoT table cell.
    assert DB.design_refusal("R1", table_rows=[cells]).startswith(expected)
    # The contract block.
    assert DB.design_refusal("R1", contract_text=f"OUTCOME: {near} ⊢ runnable").startswith(expected)


def test_dir_token_reports_the_specific_pattern() -> None:
    assert DB.token_triggers("scripts/merge-pr.sh/", DB.trigger_patterns()) == "scripts/merge-pr.sh"
    assert DB.trigger_matches("see scripts/merge-pr.sh/ here") == [
        ("scripts/merge-pr.sh/", "scripts/merge-pr.sh")
    ]


# --- round 3: lint and certification code is in the trigger set -----------


def test_checker_patterns_are_the_entry_points_then_the_rule() -> None:
    assert DB.CHECKER_ENTRY_POINTS == (
        "skills/orchestrate/ci_invocation_check.py",
        "scripts/lib/claimed-commit-check.sh",
        "scripts/verify",
        "skills/session-handoff/readiness_gate.py",
        "skills/session-handoff/row_state_lint.py",
        "skills/session-handoff/draft_review_gate.py",
        "skills/session-handoff/pr_head_sha_check.py",
        "skills/session-handoff/initiative_gate_rail.py",
    )
    assert DB.CHECKER_ROOTS == ("skills", "scripts")
    assert DB.CHECKER_SUFFIXES == (".py", ".sh")
    assert DB.CHECKER_NAME_MARKS == ("lint", "_check", "check_", "-check", "verify")
    assert DB.CHECKER_EXCLUDED_DIR == "tests"
    assert DB.CHECKER_PATTERNS == DB.CHECKER_ENTRY_POINTS + DB.CHECKER_RULE_PATTERNS
    assert "skills/**/*lint*.py" in DB.CHECKER_RULE_PATTERNS
    assert len(DB.CHECKER_RULE_PATTERNS) == 2 * 5 * 2
    for pattern in DB.CHECKER_ENTRY_POINTS:
        assert (ROOT / pattern).is_file(), pattern
        text = f"Collision group: {pattern}."
        assert DB.trigger_matches(text) == [(pattern, pattern)], pattern
        assert DB.design_refusal("R1", text) == "design_block_missing: R1", pattern
    others = set(RECEIPTS.GUARD_PATTERNS) | set(DB.PARSER_PATTERNS) | set(DB.LAUNCH_PATTERNS)
    assert not others & set(DB.CHECKER_PATTERNS)


# The entry points as they stood before GUARD_PATTERNS took five of them: every one still
# triggers, through GUARD_PATTERNS or CHECKER_ENTRY_POINTS (the disjointness test above
# keeps a path out of both).
ENTRY_POINTS_BEFORE_GUARD_TOOK_FIVE = (
    "skills/orchestrate/design_block.py",
    "skills/orchestrate/pre_seat_lint.py",
    "scripts/mk-builder-brief.py",
    "skills/orchestrate/builder_return_check.py",
    "skills/orchestrate/ci_invocation_check.py",
    "scripts/lib/claimed-commit-check.sh",
    "scripts/roll-verify.sh",
    "scripts/verify",
    "skills/session-handoff/readiness_gate.py",
    "skills/session-handoff/row_state_lint.py",
    "skills/session-handoff/draft_review_gate.py",
    "skills/session-handoff/pr_head_sha_check.py",
    "skills/session-handoff/initiative_gate_rail.py",
)


@pytest.mark.parametrize("path", ENTRY_POINTS_BEFORE_GUARD_TOOK_FIVE)
def test_every_entry_point_still_triggers(path: str) -> None:
    assert (ROOT / path).is_file(), path
    assert DB.token_triggers(path, DB.trigger_patterns()) is not None, path
    text = f"Collision group: {path}."
    assert DB.design_refusal("R1", text) == "design_block_missing: R1", path


def test_reference_states_the_checker_rule() -> None:
    text = (ROOT / "skills/chart-wave/references/00-ceremony-and-merge-class.md").read_text(
        encoding="utf-8"
    )
    assert "on any row that touches guard, certification, lint, parser or merge-path code." in text
    match = re.search(
        r"lint and certification code is `CHECKER_PATTERNS`, a rule: (.*?), plus the entry points"
        r" (.*?)\. A path",
        text,
    )
    assert match is not None
    rule, entries = match.groups()
    assert rule == (
        "any Python or shell module (`.py`, `.sh`) under `skills/` or `scripts/`, not under a"
        " `tests/` directory, whose file name contains `lint`, `_check`, `check_`, `-check` or"
        " `verify`"
    )
    marks = tuple(re.findall(r"`([^`]+)`", rule.split("whose file name contains ")[1]))
    assert marks == DB.CHECKER_NAME_MARKS
    assert tuple(re.findall(r"`([^`]+)`", entries)) == DB.CHECKER_ENTRY_POINTS


# --- round 4: the checker rule ------------------------------------------------


def _rule_selects(path: str) -> bool:
    """The checker rule as the reference states it, written apart from design_block.py."""
    parts = path.split("/")
    name = parts[-1]
    return (
        parts[0] in ("skills", "scripts")
        and "tests" not in parts[1:-1]
        and name.endswith((".py", ".sh"))
        and any(mark in name for mark in ("lint", "_check", "check_", "-check", "verify"))
    )


def test_every_tracked_checker_module_triggers() -> None:
    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--", "skills", "scripts"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    selected = [path for path in listed if _rule_selects(path)]
    # A lint entry point the enumerated list missed.
    assert "skills/chart-wave/chart_brief_lint.py" in selected
    for path in selected:
        assert DB.token_triggers(path, DB.trigger_patterns()) is not None, path
        text = f"Collision group: {path}."
        assert DB.design_refusal("R1", text) == "design_block_missing: R1", path
        assert DB.design_refusal("R1", text + "\n\n" + FULL_BLOCK) is None, path


@pytest.mark.parametrize(
    "token, pattern",
    [
        ("skills/chart-wave/chart_brief_lint.py", "skills/**/*lint*.py"),
        ("skills/_lib/made_up_lint.py", "skills/**/*lint*.py"),
        ("skills/x_lint.py", "skills/**/*lint*.py"),
        ("/Users/someone/code/claude-toolkit/skills/a/b/c_lint.sh", "skills/**/*lint*.sh"),
        ("scripts/new_check.py", "scripts/**/*_check*.py"),
        ("scripts/lib/check_rows.sh", "scripts/**/*check_*.sh"),
        ("skills/a/rows-check.py", "skills/**/*-check*.py"),
        ("scripts/verify_all.sh", "scripts/**/*verify*.sh"),
        ("SKILLS/Chart-Wave/Chart_Brief_LINT.py", "skills/**/*lint*.py"),
        ("chart_brief_lint.py", "skills/**/*lint*.py"),
        # r5: a path shorter than the pattern is compared with its last segments.
        ("docs/lint.py", "skills/**/*lint*.py"),
        ("tools/x_lint.py", "skills/**/*lint*.py"),
        ("tests/skills/x_lint.py", "skills/**/*lint*.py"),
    ],
)
def test_checker_rule_triggers(token: str, pattern: str) -> None:
    assert DB.token_triggers(token, DB.trigger_patterns()) == pattern
    text = f"Collision group: {token} here"
    assert DB.design_refusal("R1", text) == "design_block_missing: R1"
    assert DB.design_refusal("R1", text + "\n\n" + FULL_BLOCK) is None


@pytest.mark.parametrize(
    "token",
    [
        "skills/orchestrate/tests/test_pre_seat_lint_design.py",
        "scripts/tests/lint_helper.py",
        "skills/a/tests/b/c_lint.py",
        "skills/chart-wave/chart_brief_lint.md",
        "skills/orchestrate/linter.txt",
        # r5: the checker rule's own `**` never takes `tests`, even in a tail path.
        "skills/tests/x_lint.py",
        "tests/x_lint.py",
    ],
)
def test_checker_rule_leaves_tests_and_other_files(token: str) -> None:
    assert DB.token_triggers(token, DB.trigger_patterns()) is None
    assert DB.design_refusal("R1", f"Collision group: {token} here") is None




# --- round 3: where the block sits ------------------------------------------

_CELL_PARTS = "<br>- Invariant: a<br>- Observable inputs: b<br>- Grammar: c<br>- Fail-closed default: d"


def _cells(last: str) -> list[str]:
    return ["EO10", "**Fix** `scripts/merge-pr.sh`", "opus", "S", "a", last]


def test_block_after_tag_is_misplaced() -> None:
    cells = _cells("**full** (MC-3). Probe: none. TAG: BAU - why<br>DESIGN:" + _CELL_PARTS)
    assert DB.design_refusal("EO10", table_rows=[cells]) == (
        "design_block_misplaced: EO10 (DESIGN: block after the cell's TAG: suffix; it goes in"
        " the row's Constraints / gate cell before TAG:, or in the row-lines file)"
    )


def test_parts_after_tag_do_not_belong_to_the_block() -> None:
    cells = _cells("Probe: none.<br>DESIGN:<br>- Invariant: a<br> TAG: BAU - why<br>- Observable inputs: b")
    assert DB.design_refusal("EO10", table_rows=[cells]) == (
        "design_block_incomplete: observable inputs (absent)"
    )
    # TAG on the last part's own line still closes the cell after the value.
    cells = _cells("Probe: none.<br>DESIGN:" + _CELL_PARTS + " TAG: BAU - why")
    assert DB.design_refusal("EO10", table_rows=[cells]) is None


def test_block_in_another_cell_or_the_contract_is_misplaced() -> None:
    cells = _cells("Probe: none. TAG: BAU - why")
    cells[1] = "**Fix** `scripts/merge-pr.sh`<br>DESIGN:" + _CELL_PARTS
    assert DB.design_refusal("EO10", table_rows=[cells]) == (
        "design_block_misplaced: EO10 (DESIGN: block in a table cell other than the last"
        " (Constraints / gate); it goes in the row's Constraints / gate cell before TAG:,"
        " or in the row-lines file)"
    )
    contract = "contract: v3\nDESIGN:\n- Invariant: a\n- Observable inputs: b\n- Grammar: c\n- Fail-closed default: d\n"
    assert DB.design_refusal("EO10", table_rows=[_cells("Probe: none. TAG: BAU - why")], contract_text=contract) == (
        "design_block_misplaced: EO10 (DESIGN: block in the contract: v3 block; it goes in"
        " the row's Constraints / gate cell before TAG:, or in the row-lines file)"
    )


def test_row_lines_have_no_tag_boundary() -> None:
    text = TRIGGER_ROW + "TAG: BAU - why\n\n" + FULL_BLOCK
    assert DB.design_refusal("R1", text) is None


def test_opener_after_text_must_start_its_own_line() -> None:
    cells = _cells("**full** (MC-3) lint change. DESIGN:" + _CELL_PARTS + "<br> TAG: BAU - why")
    expected = (
        "design_block_misplaced: EO10 (DESIGN: must start its own line; in a cell, put <br>"
        " before it)"
    )
    assert DB.design_refusal("EO10", table_rows=[cells]) == expected
    cells = _cells("**full** (MC-3) lint change. **DESIGN:**" + _CELL_PARTS + "<br> TAG: BAU - why")
    assert DB.design_refusal("EO10", table_rows=[cells]) == expected
    # A word glued to DESIGN: is not an opener of any kind.
    cells = _cells("**full** (MC-3) lint change.XDESIGN:" + _CELL_PARTS + "<br> TAG: BAU - why")
    assert DB.design_refusal("EO10", table_rows=[cells]) == "design_block_missing: EO10"


def test_reference_states_the_br_rule_with_an_example() -> None:
    text = (ROOT / "skills/chart-wave/references/00-ceremony-and-merge-class.md").read_text(
        encoding="utf-8"
    )
    assert "`DESIGN:` must start its own line, so in a cell a `<br>` comes before it too" in text
    assert "`Probe: none.<br>DESIGN:<br>- Invariant: …` passes" in text
    assert "`Probe: none. DESIGN:<br>- Invariant: …` is refused as `design_block_misplaced`" in text


# --- round 3: the same block twice counts once --------------------------------


def test_identical_blocks_count_as_one() -> None:
    assert DB.design_refusal("R1", TRIGGER_ROW + FULL_BLOCK + "\n" + FULL_BLOCK) is None
    spaced = FULL_BLOCK.replace("- Grammar: a 40-hex", "-   Grammar:   a  40-hex")
    assert DB.design_refusal("R1", TRIGGER_ROW + FULL_BLOCK + "\n" + spaced) is None


def test_row_lines_block_and_identical_cell_block_count_as_one() -> None:
    cell = "Probe: none.<br>" + "<br>".join(FULL_BLOCK.splitlines()) + "<br> TAG: BAU - why"
    cells = _cells(cell)
    assert DB.design_refusal("EO10", TRIGGER_ROW + FULL_BLOCK, table_rows=[cells]) is None
    different = TRIGGER_ROW + FULL_BLOCK.replace("both receipts", "one receipt")
    assert DB.design_refusal("EO10", different, table_rows=[cells]) == (
        "design_block_incomplete: invariant (more than one DESIGN: block)"
    )


# --- round 3: the at-chart path ---------------------------------------------


def _chart(tmp_path: Path, rows: list[str], contracts: list[str]) -> Path:
    sot = tmp_path / "wave.md"
    sot.write_text(_sot(rows, contracts), encoding="utf-8")
    return sot




# --- round 4: curly quotes split tokens ---------------------------------------


@pytest.mark.parametrize(
    "token",
    [
        "“scripts/merge-pr.sh”",
        "scripts/merge-pr.sh’s",
        "‘scripts/merge-pr.sh’",
        "scripts/merge-pr.sh's",
    ],
)
def test_curly_quotes_split_tokens(token: str) -> None:
    text = f"Collision group: {token} here"
    assert [pattern for _, pattern in DB.trigger_matches(text)] == ["scripts/merge-pr.sh"]
    assert DB.unparsed(text) == []
    assert DB.design_refusal("R1", text) == "design_block_missing: R1"
    assert DB.design_refusal("R1", text + "\n\n" + FULL_BLOCK) is None


# --- round 4: time grows linearly with the text --------------------------------


def _ip_list(size: int) -> str:
    rng = random.Random(4289)
    addresses: list[str] = []
    while len(":".join(addresses)) < size:
        addresses.append(".".join(str(rng.randint(0, 255)) for _ in range(4)))
    return ":".join(addresses)[:size]


@pytest.mark.parametrize(
    "piece, expected",
    [
        ("=a." * 1667, None),
        (_ip_list(4300), None),
        ("a/" * 2500 + "x", None),
        ("q=" + "a/" * 2500 + "x", None),
        ("skills/" * 700 + "x", None),
        # r5: a `/` piece with `=` inside a segment is outside the grammar.
        # (the lexer strips the trailing `.` before the piece is parsed)
        ("x/" + "=a." * 1667, _unparsed("x/" + "=a." * 1666 + "=a", CHAR.format("="))),
        ("=a/" * 1667, _unparsed("=a/" * 1667, CHAR.format("="))),
        ("a/" * 2400 + "scripts/merge-pr.sh#pin", _unparsed("a/" * 2400 + "scripts/merge-pr.sh#pin", CHAR.format("#"))),
        (
            "scripts/merge-pr.sh#pin" + "=a.b" * 1200,
            _unparsed("scripts/merge-pr.sh#pin" + "=a.b" * 1200, CHAR.format("#")),
        ),
        # A bare piece holding `lint`…`.py` is suspect and must parse.
        ("=a." * 1600 + "=chart_brief_lint.py", _unparsed("=a." * 1600 + "=chart_brief_lint.py", CHAR.format("="))),
    ],
    ids=[
        "eq-a-dot-5001",
        "ip-list-4300",
        "a-slash-5001",
        "q-a-slash-5003",
        "skills-slash-4901",
        "x-slash-eq-a-dot",
        "eq-a-slash-dir",
        "a-slash-then-near-miss",
        "near-miss-then-eq-a-dot-b",
        "eq-a-dot-then-bare-lint",
    ],
)
def test_long_unbroken_pieces_finish_in_time(piece: str, expected: str | None) -> None:
    text = f"Collision group: docs/notes.md and {piece} here"
    started = time.perf_counter()
    refusal = DB.design_refusal("R1", text)
    elapsed = time.perf_counter() - started
    assert refusal == expected
    assert elapsed < 2.0, f"{elapsed:.2f}s for a {len(piece)}-character piece"


# --- the overlap automaton agrees with a recursive reference ---------------------


def _ref_sets_overlap(pattern: list[str], token: list[str]) -> bool:
    def walk(i: int, j: int) -> bool:
        if i == len(pattern) and j == len(token):
            return True
        if i < len(pattern) and pattern[i] == "**":
            return walk(i + 1, j) or (j < len(token) and walk(i, j + 1))
        if j < len(token) and token[j] == "**":
            return walk(i, j + 1) or (i < len(pattern) and walk(i + 1, j))
        if i < len(pattern) and j < len(token):
            return RP._segment_overlap(pattern[i], token[j]) and walk(i + 1, j + 1)
        return False

    return walk(0, 0)


_SEGMENTS = ("**", "*", "a", "b", "a*", "*b", "tests", "x.py", "*.py")


def test_overlap_matches_a_recursive_reference() -> None:
    rng = random.Random(20261103)
    seen = {True: 0, False: 0}
    for _ in range(3000):
        pattern = [rng.choice(_SEGMENTS) for _ in range(rng.randint(1, 5))]
        token = [rng.choice(_SEGMENTS) for _ in range(rng.randint(1, 5))]
        got = RP.overlap(pattern, token)
        assert got == _ref_sets_overlap(pattern, token), (pattern, token)
        seen[got] += 1
    # Both outcomes are exercised, so neither side can pass by always agreeing on one.
    assert seen[True] > 300 and seen[False] > 300, seen


def test_long_directory_token_does_not_exhaust_the_stack() -> None:
    token = "a/" * 3000
    assert DB.token_triggers(token, DB.trigger_patterns()) is not None
    assert RP.overlap(["scripts", "ci", "**"], ["a"] * 3000 + ["**"]) is False
    assert RP.overlap(["**", "*guard*", "**"], ["a"] * 3000 + ["**"]) is True


def test_casefold_keeps_path_punctuation() -> None:
    # The matcher casefolds each segment: no character may fold into `/`,
    # `.` or a glob character.
    special = set("/.*?[")
    for code in range(0x110000):
        char = chr(code)
        if char not in special and special & set(char.casefold()):
            raise AssertionError(f"U+{code:04X} folds to {char.casefold()!r}")


def test_trigger_segments_take_the_linear_path() -> None:
    # A segment with `?` or `[` is matched directly, which is not linear.
    for pattern in DB.trigger_patterns():
        assert "?" not in pattern and "[" not in pattern, pattern


# --- r5: every dotted basename is suspect when glued into a bare piece ------------


def test_every_dotted_basename_is_suspect_after_a_glued_prefix() -> None:
    basenames = RP.Basenames(DB.trigger_patterns())
    named = sorted(basenames.dotted)
    assert "test_import_loop_writer_identity.py" in named
    for name in named:
        # `x=` is an assignment: the value is the token, and names the file.
        assert DB.trigger_matches(f"see x={name} here"), name
        # Any other glued character is outside the grammar.
        assert DB.unparsed(f"see q@{name} here") == [(f"q@{name}", CHAR.format("@"))], name
    # A bare word with no `.` names no file, so it is neither.
    for name in ("review", "codeowners", "wait-lane"):
        assert DB.unparsed(f"see q@{name} here") == [], name
        assert DB.trigger_matches(f"see q@{name} here") == [], name


# --- round 5: `.` and `..` segments are outside the token grammar --------------

DOT_SEGMENT_NEAR = [
    # The checker rule's `tests` exclusion, reached through `..`.
    "skills/tests/../chart-wave/chart_brief_lint.py",
    "skills/tests/../_lib/made_up_lint.py",
    "skills/orchestrate/tests/../x_lint.py",
    "SKILLS/Tests/../Chart-Wave/Chart_Brief_LINT.py",
    # A guard, a parser and a name a guard glob takes, each spelled with `..`.
    "scripts/tests/../merge-pr.sh",
    "skills/orchestrate/tests/../review_split.py",
    "scripts/tests/../lane_made_up.py",
    # A `.` segment anywhere but a leading prefix.
    "scripts/./merge-pr.sh",
    "scripts/x/.././merge-pr.sh",
    # A leading `..`, and one after a character outside the name set.
    "../scripts/merge-pr.sh",
    "x=../scripts/merge-pr.sh",
    # A trigger name with no `.`, with a location, and as a directory.
    "scripts/x/../review",
    "scripts/x/../review:5",
    "skills/x/../_lib/ledger/notes.md",
    "x/../hooks/notes.md",  # `hooks` is named only by `hooks/**`
    # A glob last segment, a checker mark with no suffix, a glued trigger name.
    "skills/x/../hooks_guard",
    "skills/tests/../chart-wave/chart_brief_lint",
    "scripts/tests/../merge-pr.sh#pin",
]


@pytest.mark.parametrize(
    "piece",
    DOT_SEGMENT_NEAR
    + [
        # r5: a leading `./` is a dot segment too, whatever the name.
        "./scripts/merge-pr.sh",
        "././skills/orchestrate/review_split.py",
        "./scripts/lane_made_up.py",
        "./skills/chart-wave/chart_brief_lint.py",
        # r5: a dot segment refuses whether or not a trigger name follows it.
        "docs/../notes.md",
        "../docs/notes.md",
        "docs/./notes.md",
        "handback/L8-r1/../L8-r2/handback-L8.md",
        # The r4 evidence gap: a glob after `..`.
        "scripts/x/../merge-*.sh",
        "scripts/x/../merge-pr.*",
    ],
)
def test_dot_segment_tokens_refuse_even_with_a_block(piece: str) -> None:
    text = f"Collision group: {piece} here"
    assert DB.trigger_matches(text) == [], piece
    assert DB.unparsed(text) == [(piece, DOT)]
    refusal = DB.design_refusal("R1", text + "\n\n" + FULL_BLOCK)
    assert refusal == _unparsed(piece, DOT)
    assert DB.design_refusal("R1", text) == refusal


def test_a_three_dot_segment_is_a_name() -> None:
    text = "Collision group: docs/.../notes.md here"
    assert DB.trigger_matches(text) == []
    assert DB.unparsed(text) == []
    assert DB.design_refusal("R1", text) is None




@pytest.mark.parametrize(
    "piece, expected",
    [
        ("../a/" * 1000 + "x", _unparsed("../a/" * 1000 + "x", DOT)),
        (
            "../" + "/".join(f"c{index}.py" for index in range(1500)),
            _unparsed("../" + "/".join(f"c{index}.py" for index in range(1500)), DOT),
        ),
        ("a/../" * 1000 + "merge-pr.sh#pin", _unparsed("a/../" * 1000 + "merge-pr.sh#pin", DOT)),
    ],
    ids=["dot-dot-a-slash", "dot-dot-distinct-components", "dot-dot-then-glued-name"],
)
def test_long_dot_segment_pieces_finish_in_time(piece: str, expected: str | None) -> None:
    text = f"Collision group: docs/notes.md and {piece} here"
    started = time.perf_counter()
    refusal = DB.design_refusal("R1", text)
    elapsed = time.perf_counter() - started
    assert refusal == expected
    assert elapsed < 2.0, f"{elapsed:.2f}s for a {len(piece)}-character piece"


REFERENCE_PATH_GRAMMAR = (
    "A path in row text is read by a closed grammar: an optional `NAME=`, an optional `/` or `~/`"
    " root (or a leading `$VAR`), segments of letters, digits, `.`, `_`, `*` and `-` that are never"
    " empty, `.` or `..` (a glob is `*` or `**`, and a `<name>` placeholder may stand in or inside a"
    " segment), an optional trailing `/`, and at most one `:N`, `:N-M`, `::name` or `#N` suffix.",
    "Any piece of row text that holds a `/`, a `\\`, `&#`, a slash lookalike or a trigger file name"
    " and does not parse is refused as `design_path_unparsed: <row> (token '<piece>': <cause>)`,"
    " even with a block, naming the first cause of: an empty segment, a `.` or `..` segment"
    " (`./install.sh`, `skills/tests/../chart-wave/chart_brief_lint.py`), a character outside that"
    " set (`scripts/merge-pr.sh#pin`), a suffix (`scripts/merge-pr.sh:L5`), or a URL whose path"
    " names a trigger file.",
    "Only a parsed path is matched against the trigger set, under any leading directories and by"
    " its trailing segments (`orchestrate/SKILL.md` names `skills/orchestrate/SKILL.md`), with a"
    " placeholder or `$VAR` read as any name, so write each path from the repo root and keep a ref,"
    " anchor or price apart from it.",
)


def test_reference_states_the_path_grammar() -> None:
    text = (ROOT / "skills/chart-wave/references/00-ceremony-and-merge-class.md").read_text(
        encoding="utf-8"
    )
    assert " ".join(REFERENCE_PATH_GRAMMAR) in text
    # Its examples behave as the reference says.
    for example, cause in (
        ("./install.sh", DOT),
        ("skills/tests/../chart-wave/chart_brief_lint.py", DOT),
        ("scripts/merge-pr.sh#pin", CHAR.format("#")),
        ("scripts/merge-pr.sh:L5", SUFFIX),
    ):
        assert DB.unparsed(f"Collision group: {example} here") == [(example, cause)]
    assert DB.trigger_matches("Collision group: orchestrate/SKILL.md here") == [
        ("orchestrate/SKILL.md", "skills/orchestrate/SKILL.md")
    ]


# --- an unknown part inside a block (DESIGN-BLOCK-UNKNOWN-PART1) ----------------


def unknown_part(label: str) -> str:
    return (
        f"design_block_unknown_part: {label} (a list-bullet label inside a DESIGN: block before its "
        "four parts are named; the block holds only invariant, observable inputs, grammar, "
        "fail-closed default, so end it with a blank line before any other label)"
    )


PRECEDENCE = "- Precedence: the owner's exception line wins over the pass line.\n"
# The ALPHA shape: Invariant, Observable inputs, Grammar, a bullet Precedence
# line, Fail-closed default.
ALPHA_BLOCK = FULL_BLOCK.replace("- Fail-closed default:", PRECEDENCE + "- Fail-closed default:")


def test_the_alpha_shape_refuses_the_unknown_part_by_name() -> None:
    assert DB.design_refusal("R1", TRIGGER_ROW + ALPHA_BLOCK) == unknown_part("precedence")
    assert DB.unknown_part_refusal(TRIGGER_ROW + ALPHA_BLOCK) == unknown_part("precedence")


@pytest.mark.parametrize(
    "line, label",
    [
        ("- Precedence: x", "precedence"),
        ("* Precedence: x", "precedence"),
        ("+ Precedence: x", "precedence"),
        ("- **Precedence:** x", "precedence"),
        ("- **Precedence**: x", "precedence"),
        ("- PRECEDENCE: x", "precedence"),
        ("-   Owner   note  : x", "owner note"),
        ("- Precedence:", "precedence"),
    ],
)
def test_each_bullet_label_form_is_an_unknown_part(line: str, label: str) -> None:
    text = TRIGGER_ROW + FULL_BLOCK.replace("- Grammar:", line + "\n- Grammar:")
    assert DB.design_refusal("R1", text) == unknown_part(label)


@pytest.mark.parametrize(
    "line",
    ["Precedence: x", "**Precedence:** x", "", "- Precedence x", "- `Precedence`: x"],
    ids=["no-bullet", "bold-no-bullet", "blank", "no-colon", "backticked-label"],
)
def test_a_line_that_is_no_bullet_label_still_ends_the_block(line: str) -> None:
    text = TRIGGER_ROW + FULL_BLOCK.replace("- Fail-closed default:", line + "\n- Fail-closed default:")
    assert DB.design_refusal("R1", text) == "design_block_incomplete: fail-closed default (absent)"
    assert DB.unknown_part_refusal(text) is None


def test_after_all_four_parts_a_bullet_label_ends_the_block_silently() -> None:
    assert DB.design_refusal("R1", TRIGGER_ROW + FULL_BLOCK + PRECEDENCE) is None
    assert DB.design_refusal("R1", TRIGGER_ROW + FULL_BLOCK + "\n" + PRECEDENCE) is None
    assert DB.unknown_part_refusal(TRIGGER_ROW + FULL_BLOCK + PRECEDENCE) is None


def test_an_opener_inside_a_block_starts_the_next_block() -> None:
    text = TRIGGER_ROW + FULL_BLOCK.replace("- Fail-closed default:", "- DESIGN:\n- Fail-closed default:")
    assert DB.design_refusal("R1", text) == "design_block_incomplete: invariant (more than one DESIGN: block)"


def test_the_first_unknown_part_in_text_order_is_named() -> None:
    first = FULL_BLOCK.replace("- Grammar:", "- Scope: x\n- Grammar:")
    second = FULL_BLOCK.replace("- Grammar:", "- Precedence: x\n- Grammar:")
    assert DB.design_refusal("R1", TRIGGER_ROW + first + "\n" + second) == unknown_part("scope")


def test_an_unknown_part_in_a_table_cell_refuses() -> None:
    cells = [
        "EO10", "**Merge helper** in `scripts/merge-pr.sh`", "opus", "S", "audit",
        "**full** (MC-3).<br>DESIGN:<br>- Invariant: a<br>- Observable inputs: b<br>- Grammar: c"
        "<br>- Precedence: e<br>- Fail-closed default: d<br> TAG: BAU - why",
    ]
    assert DB.design_refusal("EO10", table_rows=[cells]) == unknown_part("precedence")
    assert DB.unknown_part_refusal(table_rows=[cells]) == unknown_part("precedence")
    # After TAG: the text is outside, so no block there is read.
    cells[5] = "**full** (MC-3). TAG: BAU - why<br>DESIGN:<br>- Invariant: a<br>- Precedence: e"
    assert DB.unknown_part_refusal(table_rows=[cells]) is None


def test_unknown_part_refusal_reads_rows_with_no_trigger_file() -> None:
    """design_refusal reads trigger rows only; the gate's check reads every row."""
    text = "Collision group: docs/notes.md\n\n" + ALPHA_BLOCK
    assert DB.design_refusal("R1", text) is None
    assert DB.unknown_part_refusal(text) == unknown_part("precedence")



# --- pre_seat_lint --item: a ledger item's spec ---------------------------------
#
# Every ledger here is a temporary database under tmp_path; LEDGER_DB is removed
# from the environment so the live ledger is never read.

ITEM = "LEDGER-BORN1"
TIER_2 = "\nDESIGN-TIER: 2\n"
ITEM_PASS = {
    "title": "pre_seat_lint lints a ledger item's spec",
    "body_md": TRIGGER_ROW + FULL_BLOCK + TIER_2,
    "acceptance": "The lint passes a ledger-born item by its spec alone.",
    "size": "M",
    "merge_class": "MC-2",
}
ITEM_NO_BLOCK = {**ITEM_PASS, "title": "an earlier draft", "body_md": TRIGGER_ROW + "Tests: the usual.\n"}
NON_TRIGGER_ROW = "Collision group: docs/notes.md, README.md.\n\n"


def _ledger_modules():
    LINT._row_item_module()  # puts the repository's skills/_lib first on sys.path
    from ledger.store import open_ledger
    from ledger.verbs.spec import set_spec

    return open_ledger, set_spec


def _item_db(tmp_path: Path, *specs: dict, item_id: str = ITEM) -> Path:
    open_ledger, set_spec = _ledger_modules()
    db = tmp_path / "ledger" / "ledger.db"
    db.parent.mkdir(exist_ok=True)
    with open_ledger(db) as lg:
        lg.append(
            kind="item.created", item_id=item_id, idempotency_key=f"seed:{item_id}",
            payload={"type": "ticket", "title": "placeholder", "status": "open"},
        )
        for spec in specs:
            set_spec(lg, item_id, spec, harness="pytest")
    return db


def _add_spec(db: Path, spec: dict, item_id: str = ITEM) -> None:
    open_ledger, set_spec = _ledger_modules()
    with open_ledger(db, create=False) as lg:
        set_spec(lg, item_id, spec, harness="pytest")


def _spec_events(db: Path, item_id: str = ITEM) -> list:
    open_ledger, _set_spec = _ledger_modules()
    with open_ledger(db, create=False) as lg:
        return lg.events(item_id=item_id, kind="item.spec")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


def _records(scratch: Path, event_id: int, row: str = ITEM) -> list[Path]:
    return sorted(scratch.glob(f"lint-item-{row}.e{event_id}.*.json"))


def _single_record(scratch: Path) -> Path:
    records = list(scratch.glob(f"lint-item-{ITEM}.e*.*.json"))
    assert len(records) == 1, records
    return records[0]


def _record(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _lint_item(capsys, *argv: str) -> tuple[int, str, str]:
    code = LINT.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture
def no_ledger_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEDGER_DB", raising=False)


def test_item_passes_from_its_current_spec(tmp_path: Path, capsys, no_ledger_env, monkeypatch) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    before = _digest(db)
    [event] = _spec_events(db)
    scratch = tmp_path / "scratch"

    import ledger.store

    def writable_open(*_args, **_kwargs):
        raise AssertionError("pre_seat_lint --item opened the ledger writable")

    monkeypatch.setattr(ledger.store, "open_ledger", writable_open)
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))

    assert (code, err) == (0, "")
    assert out.splitlines() == [
        f"design tier {ITEM}: declared 2, floor 2, signals merge-path",
        "contract: n/a (ledger spec)",
        f"item lint: OK ({ITEM} spec version 1, item.spec event {event.id})",
    ]
    artifact = json.loads(_single_record(scratch).read_text(encoding="utf-8"))
    assert artifact["source"] == {
        "kind": "ledger-item",
        "item_id": ITEM,
        "db": str(db.resolve()),
        "spec_version": 1,
        "spec_event_id": event.id,
        "content_hash": event.payload["content_hash"],
    }
    assert artifact["verdict"] == "pass"
    assert artifact["refusal"] is None
    assert artifact["contract"] == "contract: n/a (ledger spec)"
    assert len(list(scratch.iterdir())) == 1
    assert not (scratch / "lint-summary.json").exists()
    assert _digest(db) == before


def test_item_lints_the_newest_spec_event(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_NO_BLOCK, ITEM_PASS)
    before = _digest(db)
    first, newest = _spec_events(db)
    scratch = tmp_path / "scratch"
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert (code, err) == (0, "")
    assert out.splitlines()[-1] == f"item lint: OK ({ITEM} spec version 2, item.spec event {newest.id})"
    source = json.loads(_single_record(scratch).read_text(encoding="utf-8"))["source"]
    assert (source["spec_version"], source["spec_event_id"], source["content_hash"]) == (
        2, newest.id, newest.payload["content_hash"],
    )
    assert first.id < newest.id

    # The other order: the newest spec has no block, so the item is refused.
    other = tmp_path / "other"
    other.mkdir()
    db2 = _item_db(other, ITEM_PASS, ITEM_NO_BLOCK)
    other_scratch = other / "scratch"
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db2), "--scratch", str(other_scratch))
    assert code == 1
    assert err == f"{ITEM}: refused: design_block_missing: {ITEM}\n"
    artifact = json.loads(_single_record(other_scratch).read_text(encoding="utf-8"))
    assert (artifact["verdict"], artifact["refusal"]) == ("refused", f"design_block_missing: {ITEM}")
    assert artifact["source"]["spec_version"] == 2
    assert _digest(db) == before


def test_item_spec_event_pin_must_be_the_newest(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_NO_BLOCK, ITEM_PASS)
    first, newest = _spec_events(db)
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--spec-event", str(newest.id))
    assert (code, err) == (0, "")
    scratch = tmp_path / "scratch"
    code, out, err = _lint_item(
        capsys, "--item", ITEM, "--db", str(db), "--spec-event", str(first.id), "--scratch", str(scratch)
    )
    assert code == 2
    assert out == ""
    assert err.startswith(f"lint_item_spec_stale: {ITEM}: --spec-event {first.id} is not the newest")
    assert not scratch.exists()


def test_item_spec_appended_after_the_snapshot_is_stale(
    tmp_path: Path, capsys, no_ledger_env, monkeypatch
) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    [linted] = _spec_events(db)
    original = LINT._fresh_read
    calls: list[str] = []

    def append_then_read(lg, row_id):
        calls.append(row_id)
        _add_spec(db, {**ITEM_PASS, "title": "a second spec written mid-lint"})
        return original(lg, row_id)

    monkeypatch.setattr(LINT, "_fresh_read", append_then_read)
    scratch = tmp_path / "scratch"
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert calls == [ITEM]
    _first, appended = _spec_events(db)
    assert code == 2
    assert out == ""
    assert err == (
        f"lint_item_spec_stale: {ITEM}: linted item.spec event {linted.id}, "
        f"the ledger now holds {appended.id}\n"
    )
    assert not scratch.exists()


def test_item_rm_id_created_after_the_snapshot_is_stale(
    tmp_path: Path, capsys, no_ledger_env, monkeypatch
) -> None:
    """The fresh read resolves the id again: an `rm-<ID>` item created after
    the snapshot now wins the resolution, so the lint of `<ID>` is stale."""
    db = _item_db(tmp_path, ITEM_PASS)
    [linted] = _spec_events(db)
    open_ledger, set_spec = _ledger_modules()
    original = LINT._fresh_read

    def create_preferred_then_read(lg, row_id):
        with open_ledger(db, create=False) as writer:
            writer.append(
                kind="item.created", item_id=f"rm-{ITEM}", idempotency_key=f"seed:rm-{ITEM}",
                payload={"type": "ticket", "title": "legacy", "status": "open"},
            )
            set_spec(writer, f"rm-{ITEM}", ITEM_NO_BLOCK, harness="pytest")
        return original(lg, row_id)

    monkeypatch.setattr(LINT, "_fresh_read", create_preferred_then_read)
    scratch = tmp_path / "scratch"
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    [preferred] = _spec_events(db, item_id=f"rm-{ITEM}")
    assert code == 2
    assert out == ""
    assert err == (
        f"lint_item_spec_stale: {ITEM}: linted item.spec event {linted.id}, {ITEM} now "
        f"resolves to rm-{ITEM} (item.spec event {preferred.id})\n"
    )
    assert not scratch.exists()
    # Without the race, the current lint selects rm-<ID> and refuses its spec.
    monkeypatch.setattr(LINT, "_fresh_read", original)
    code, _out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db))
    assert (code, err) == (1, f"{ITEM}: refused: design_block_missing: {ITEM}\n")


_UP = "." + "."
_SEP = "/"


@pytest.mark.parametrize(
    "bad",
    [
        _SEP.join([_UP, _UP, "escaped"]),
        _SEP.join(["ITEM1", _UP, _UP, "escaped"]),
        "ITEM1" + _SEP + "x",
        _UP,
        "",
        ".hidden",
        "-flag",
        "_lead",
        "ITEM 1",
        "ITEM1\n",
        "ITEM1\\x",
        "ITÉM1",
    ],
)
def test_item_outside_the_row_id_grammar_is_refused_first(
    tmp_path: Path, capsys, no_ledger_env, bad: str
) -> None:
    """Refused before any lookup or path is built: no --db or LEDGER_DB is
    configured, and nothing appears anywhere under tmp_path."""
    scratch = tmp_path / "work" / "scratch"
    before = _tree(tmp_path)
    code, out, err = _lint_item(capsys, f"--item={bad}", "--scratch", str(scratch))
    assert code == 2
    assert out == ""
    assert err == f"lint_item_bad_id: {bad!r} is not [A-Za-z0-9][A-Za-z0-9._-]*\n"
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("good", ["A", "9", "ITEM1", "a.b", "a..b", "A-B_C.1", "rm-X"])
def test_item_ids_in_the_grammar_reach_the_ledger(tmp_path: Path, capsys, no_ledger_env, good: str) -> None:
    code, _out, err = _lint_item(capsys, f"--item={good}")
    assert code == 2
    assert err == "lint_item_ledger_unconfigured: no --db and no LEDGER_DB\n"


def test_item_ledger_from_ledger_db(tmp_path: Path, capsys, monkeypatch) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    monkeypatch.setenv("LEDGER_DB", str(db))
    code, _out, err = _lint_item(capsys, "--item", ITEM)
    assert (code, err) == (0, "")
    # An explicit empty --db is no database: it never falls back to LEDGER_DB.
    code, _out, err = _lint_item(capsys, "--item", ITEM, "--db=")
    assert code == 2
    assert err.startswith("lint_item_ledger_unconfigured: ")


def test_item_missing_or_unmigrated_ledger_is_unreadable(tmp_path: Path, capsys, no_ledger_env) -> None:
    missing = tmp_path / "absent" / "ledger.db"
    missing.parent.mkdir()
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(missing))
    assert (code, out) == (2, "")
    assert err.startswith("lint_item_ledger_unreadable: ") and err.count("\n") == 1
    assert not missing.exists()

    import sqlite3

    bare = tmp_path / "bare" / "ledger.db"
    bare.parent.mkdir()
    conn = sqlite3.connect(bare)
    conn.execute("CREATE TABLE unrelated (x)")
    conn.commit()
    conn.close()
    before = _digest(bare)
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(bare))
    assert (code, out) == (2, "")
    assert err.startswith("lint_item_ledger_unreadable: ")
    assert _digest(bare) == before


def test_item_absent_from_the_ledger(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_PASS, item_id="OTHER1")
    before = _digest(db)
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db))
    assert (code, out) == (2, "")
    assert err.startswith(f"lint_item_absent: no item rm-{ITEM} or {ITEM} in ")
    assert _digest(db) == before


def test_item_without_a_spec(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path)
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db))
    assert (code, out) == (2, "")
    assert err == f"lint_item_no_spec: {ITEM} has no item.spec event\n"


@pytest.mark.parametrize(
    "change, field",
    [
        ({"size": None}, "size"),
        ({"merge_class": None}, "merge_class"),
        ({"title": "two\nlines"}, "title"),
        ({"body_md": "   "}, "body_md"),
        ({"acceptance": " "}, "acceptance"),
    ],
)
def test_item_spec_dispatch_cannot_render_is_unreadable(
    tmp_path: Path, capsys, no_ledger_env, change: dict, field: str
) -> None:
    spec = {key: value for key, value in {**ITEM_PASS, **change}.items() if value is not None}
    # Since ledger v0.4.0 a two-line title is refused at write; specs written
    # before that rule still read. Plant the spec as an older ledger wrote it:
    # the write-time item-text rule is off for the seed only.
    _ledger_modules()
    import ledger.store as ledger_store

    with mock.patch.object(
        ledger_store, "refuse_display_control_characters", lambda kind, payload: None
    ):
        db = _item_db(tmp_path, spec)
    [event] = _spec_events(db)
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db))
    assert (code, out) == (2, "")
    assert err == f"lint_item_spec_unreadable {field}: {ITEM} spec event {event.id}\n"


def test_item_resolves_the_legacy_rm_id_first(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_PASS, item_id=f"rm-{ITEM}")
    open_ledger, set_spec = _ledger_modules()
    with open_ledger(db, create=False) as lg:
        lg.append(
            kind="item.created", item_id=ITEM, idempotency_key=f"seed:{ITEM}",
            payload={"type": "ticket", "title": "placeholder", "status": "open"},
        )
        set_spec(lg, ITEM, ITEM_NO_BLOCK, harness="pytest")
    scratch = tmp_path / "scratch"
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert (code, err) == (0, "")
    assert f"item lint: OK (rm-{ITEM} spec version 1" in out
    source = json.loads(_single_record(scratch).read_text(encoding="utf-8"))["source"]
    assert source["item_id"] == f"rm-{ITEM}"


def test_item_non_trigger_spec_with_an_unknown_part_is_refused(tmp_path: Path, capsys, no_ledger_env) -> None:
    """Dispatch refuses an unknown part on every row (design_tier `_check_parts`),
    so the lint does too, though `design_refusal` reads no block on this row."""
    body = NON_TRIGGER_ROW + ALPHA_BLOCK
    assert DB.design_refusal(ITEM, body) is None
    db = _item_db(tmp_path, {**ITEM_PASS, "body_md": body})
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db))
    assert code == 1
    assert out.splitlines() == [
        f"design tier {ITEM}: declared none, floor 0, signals none",
        "contract: n/a (ledger spec)",
    ]
    assert err == f"{ITEM}: refused: {unknown_part('precedence')}\n"


def test_item_trigger_spec_without_a_tier_is_refused(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, {**ITEM_PASS, "body_md": TRIGGER_ROW + FULL_BLOCK})
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db))
    assert code == 1
    assert out.splitlines()[0] == f"design tier {ITEM}: refused"
    assert err.startswith(f"{ITEM}: refused: design_tier_missing: {ITEM} (floor 2: ")


@pytest.mark.parametrize(
    "argv",
    [
        ["--item", ITEM, "--sot", "wave.md"],
        ["--item", ITEM, "--at-chart", "wave.md", "--queue", "EO"],
        ["--db", "ledger.db", "--at-chart", "wave.md", "--queue", "EO"],
        ["--spec-event", "3", "--at-chart", "wave.md", "--queue", "EO"],
        ["--item", ITEM, "--spec-event", "0"],
        ["--item", ITEM, "--spec-event", "03"],
        ["--item", ITEM, "--spec-event", "x"],
        ["--item", ITEM, "--spec-event=-1"],
    ],
)
def test_item_flag_grammar(argv: list[str], capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        LINT.parse_args(argv)
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "extra, flag",
    [
        (["--queue", "EO"], "--queue"),
        (["--queue-section", "A"], "--queue-section"),
        (["--revision", "abc"], "--revision"),
        (["--standard", "s.md"], "--standard"),
        (["--enum-reference", "e.md"], "--enum-reference"),
        (["--harness", "claude"], "--harness"),
        (["--model", "haiku"], "--model"),
        (["--confirm-model", "m"], "--confirm-model"),
        (["--linter-command", "true"], "--linter-command"),
        (["--confirm-command", "true"], "--confirm-command"),
        (["--timeout", "600"], "--timeout"),
        (["--fresh"], "--fresh"),
        (["--queue-s", "A"], "--queue-section"),
    ],
)
def test_item_rejects_sot_only_flags(extra: list[str], flag: str, capsys) -> None:
    """Refused even at the flag's default value or as an abbreviation."""
    with pytest.raises(SystemExit) as exc:
        LINT.parse_args(["--item", ITEM, *extra])
    assert exc.value.code == 2


def test_item_takes_its_own_flags(tmp_path: Path) -> None:
    args = LINT.parse_args(
        ["--item", ITEM, "--db", "l.db", "--spec-event", "3", "--scratch", str(tmp_path)]
    )
    assert (args.item, args.db, args.spec_event, args.scratch) == (ITEM, "l.db", "3", str(tmp_path))


def test_item_cli_exit_codes(tmp_path: Path) -> None:
    import os

    env = {key: value for key, value in os.environ.items() if key != "LEDGER_DB"}
    db = _item_db(tmp_path, ITEM_PASS)
    before = _digest(db)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--item", ITEM, "--db", str(db)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert (proc.returncode, proc.stderr) == (0, "")
    assert proc.stdout.splitlines()[1] == "contract: n/a (ledger spec)"
    assert _digest(db) == before
    _add_spec(db, ITEM_NO_BLOCK)
    before = _digest(db)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--item", ITEM, "--db", str(db)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert (proc.returncode, proc.stderr) == (1, f"{ITEM}: refused: design_block_missing: {ITEM}\n")
    assert _digest(db) == before
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--item", ITEM],
        capture_output=True, text=True, env=env, check=False,
    )
    assert (proc.returncode, proc.stdout) == (2, "")
    assert proc.stderr == "lint_item_ledger_unconfigured: no --db and no LEDGER_DB\n"


# --- PSLDESIGN1 B-D: record-only scratch and no trust anchor -------------------


def _entry_state(path: Path) -> tuple[bytes, int, int]:
    st = path.lstat()
    return (path.read_bytes() if path.is_file() and not path.is_symlink() else b"", st.st_ino, st.st_mode)


def _bad_part_spec() -> dict:
    return {**ITEM_PASS, "body_md": NON_TRIGGER_ROW + ALPHA_BLOCK}


def test_item_writes_its_artifact_by_plain_path(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    [event] = _spec_events(db)
    scratch = tmp_path / "missing" / "scratch"
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert (code, err) == (0, "")
    [record] = _records(scratch, event.id)
    assert list(scratch.iterdir()) == [record]
    payload = _record(record)
    assert payload["source"] == {
        "kind": "ledger-item", "item_id": ITEM, "db": str(db.resolve()),
        "spec_version": 1, "spec_event_id": event.id,
        "content_hash": event.payload["content_hash"],
    }
    assert payload["verdict"] == "pass"
    assert payload["tier_line"] in out
    assert not list(scratch.glob("lint-summary*.json"))


def test_item_refused_spec_writes_a_refused_artifact(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, _bad_part_spec())
    [event] = _spec_events(db)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    code, _out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert code == 1
    payload = _record(_records(scratch, event.id)[0])
    assert payload["verdict"] == "refused"
    assert payload["refusal"] == unknown_part("precedence")
    assert err == f"{ITEM}: refused: {unknown_part('precedence')}\n"


def test_item_symlinked_scratch_is_followed(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    [event] = _spec_events(db)
    target = tmp_path / "target"
    target.mkdir()
    scratch = tmp_path / "scratch"
    scratch.symlink_to(target, target_is_directory=True)
    code, _out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert (code, err) == (0, "")
    assert len(_records(target, event.id)) == 1
    assert scratch.is_symlink()


def test_item_scratch_under_a_symlinked_ancestor_is_followed(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    [event] = _spec_events(db)
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    scratch = link / "sub"
    code, _out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert (code, err) == (0, "")
    assert len(_records(target / "sub", event.id)) == 1


def test_item_write_and_search_only_scratch_is_accepted(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    [event] = _spec_events(db)
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o300)
    try:
        code, _out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    finally:
        scratch.chmod(0o700)
    assert (code, err) == (0, "")
    assert _record(_records(scratch, event.id)[0])["verdict"] == "pass"


def test_item_unwritable_scratch_is_a_named_exit_2(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    scratch = tmp_path / "scratch"
    scratch.write_bytes(b"keep")
    before = _entry_state(scratch)
    code, out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert code == 2
    assert out == ""
    assert err.startswith("lint_item_artifact_unwritable: ") and err.count("\n") == 1
    assert _entry_state(scratch) == before


def test_item_never_replaces_an_existing_entry(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    [event] = _spec_events(db)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    existing = {
        scratch / f"lint-item-{ITEM}.json": b"not an artifact\n",
        scratch / f"lint-item-{ITEM}.e{event.id}.forged.json": b'{"verdict":"pass"}\n',
        scratch / "notes.txt": b"notes\n",
    }
    for path, data in existing.items():
        path.write_bytes(data)
    before = {path: _entry_state(path) for path in existing}
    code, _out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert (code, err) == (0, "")
    assert {path: _entry_state(path) for path in existing} == before
    records = _records(scratch, event.id)
    assert len(records) == 2
    assert sum(_record(path).get("source", {}).get("kind") == "ledger-item" for path in records) == 1


def test_item_leaves_a_symlink_at_the_old_name_alone(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    [event] = _spec_events(db)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    victim = tmp_path / "victim.json"
    victim.write_bytes(b"victim\n")
    old = scratch / f"lint-item-{ITEM}.json"
    old.symlink_to(victim)
    before = (old.lstat().st_ino, old.readlink(), victim.read_bytes())
    code, _out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert (code, err) == (0, "")
    assert (old.lstat().st_ino, old.readlink(), victim.read_bytes()) == before
    assert len(_records(scratch, event.id)) == 1


@pytest.mark.parametrize("alias", ["leaf", "ancestor"])
def test_item_alias_target_files_keep_their_bytes(tmp_path: Path, capsys, no_ledger_env, alias: str) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    [event] = _spec_events(db)
    target = tmp_path / "target"
    target.mkdir()
    if alias == "leaf":
        resolved = target
        scratch = tmp_path / "scratch"
        scratch.symlink_to(target, target_is_directory=True)
    else:
        resolved = target / "sub"
        resolved.mkdir()
        link = tmp_path / "link"
        link.symlink_to(target, target_is_directory=True)
        scratch = link / "sub"
    names = [f"lint-item-{ITEM}.json", f"lint-item-{ITEM}.e{event.id}.old.json", "a", "b"]
    for name in names:
        (resolved / name).write_bytes((name + "\n").encode())
    before = {name: _entry_state(resolved / name) for name in names}
    code, _out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
    assert (code, err) == (0, "")
    assert {name: _entry_state(resolved / name) for name in names} == before
    assert len(_records(resolved, event.id)) == 2


def test_item_second_run_adds_a_second_record(tmp_path: Path, capsys, no_ledger_env) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    [event] = _spec_events(db)
    scratch = tmp_path / "scratch"
    assert _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))[0] == 0
    [first] = _records(scratch, event.id)
    before = _entry_state(first)
    assert _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))[0] == 0
    assert len(_records(scratch, event.id)) == 2
    assert _entry_state(first) == before


def test_item_mode_calls_no_replace_rename_or_unlink(tmp_path: Path, capsys, no_ledger_env, monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("item mode used a replacement/removal primitive")
    for name in ("replace", "rename", "unlink", "remove"):
        monkeypatch.setattr(LINT.os, name, forbidden)
    monkeypatch.setattr(Path, "unlink", forbidden)
    for index, spec in enumerate((ITEM_PASS, _bad_part_spec())):
        root = tmp_path / str(index)
        root.mkdir()
        db = _item_db(root, spec)
        scratch = root / "scratch"
        if index:
            scratch.mkdir()
        code, _out, _err = _lint_item(capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch))
        assert code == index
        assert len(list(scratch.glob(f"lint-item-{ITEM}.e*.*.json"))) == 1


def test_item_without_scratch_writes_nothing(tmp_path: Path, capsys, no_ledger_env, monkeypatch) -> None:
    db = _item_db(tmp_path, ITEM_PASS)
    # open_ledger_readonly may create SQLite WAL side files in a writable
    # directory; warm that documented read state before measuring this run.
    assert _lint_item(capsys, "--item", ITEM, "--db", str(db))[0] == 0
    before_ledger = _tree(db.parent)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    code, _out, err = _lint_item(capsys, "--item", ITEM, "--db", str(db))
    assert (code, err) == (0, "")
    assert _tree(cwd) == []
    assert _tree(db.parent) == before_ledger


def test_sot_and_item_modes_share_the_scratch_rule(tmp_path: Path, capsys, no_ledger_env) -> None:
    # The shared helper is the path contract both modes call; exercise all four
    # accepted path states, then prove item mode writes through each result.
    states = ("absent", "leaf", "ancestor", "mode")
    for state in states:
        root = tmp_path / state
        root.mkdir()
        target = root / "target"
        if state == "leaf":
            target.mkdir()
            scratch = root / "scratch"
            scratch.symlink_to(target, target_is_directory=True)
        elif state == "ancestor":
            target.mkdir()
            link = root / "link"
            link.symlink_to(target, target_is_directory=True)
            scratch = link / "sub"
        else:
            scratch = root / "scratch"
            if state == "mode":
                scratch.mkdir(mode=0o300)
        try:
            assert LINT._scratch_dir(str(scratch)) == scratch.resolve()
            db = _item_db(root, ITEM_PASS)
            code, _out, err = _lint_item(
                capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch)
            )
        finally:
            if state == "mode":
                scratch.chmod(0o700)
        assert (code, err) == (0, "")


def test_item_lint_never_reads_its_own_artifact(tmp_path: Path, capsys, no_ledger_env) -> None:
    for label, spec, forged_verdict, expected_code, expected_verdict in (
        ("pass-on-bad", _bad_part_spec(), "pass", 1, "refused"),
        ("refused-on-good", ITEM_PASS, "refused", 0, "pass"),
    ):
        root = tmp_path / label
        root.mkdir()
        db = _item_db(root, spec)
        [event] = _spec_events(db)
        scratch = root / "scratch"
        scratch.mkdir()
        forged = scratch / f"lint-item-{ITEM}.e{event.id}.forged.json"
        forged.write_text(json.dumps({
            "source": {"spec_event_id": event.id, "content_hash": event.payload["content_hash"]},
            "verdict": forged_verdict,
        }) + "\n", encoding="utf-8")
        before = _entry_state(forged)
        code, _out, _err = _lint_item(
            capsys, "--item", ITEM, "--db", str(db), "--scratch", str(scratch)
        )
        assert code == expected_code
        assert _entry_state(forged) == before
        new = [path for path in _records(scratch, event.id) if path != forged]
        assert len(new) == 1 and _record(new[0])["verdict"] == expected_verdict




def filing_body(intent="MECHANICAL", origin="AI-inferred(from a probe)"):
    return (f"**{ITEM}**\ncontract: v3\nINTENT: {intent}\nORIGIN: {origin}\n"
            "GOAL: RELIABILITY\nOUTCOME: persist state in storage\n"
            "QUESTIONS: none\nDECISIONS: none yet\n\n" + TRIGGER_ROW + FULL_BLOCK + TIER_2)


@pytest.mark.parametrize("mode", ["body", "item"])
@pytest.mark.parametrize("kind", ["unquoted", "malformed", "duplicate", "missing", "bounded", "quoted"])
def test_filed_body_contract_provenance(tmp_path, capsys, no_ledger_env, mode, kind):
    body = filing_body()
    if kind == "malformed":
        body = body.replace("ORIGIN: AI-inferred(from a probe)\n", "")
    elif kind == "duplicate":
        body += "\n" + filing_body()
    elif kind == "missing":
        body = TRIGGER_ROW + FULL_BLOCK + TIER_2
    elif kind == "bounded":
        body = filing_body(intent="BOUNDED_EXPERIMENT")
    elif kind == "quoted":
        body = filing_body(origin='verbatim-Andrew "persist sample rows to disk" (session #330, 2026-10-02)')
    if mode == "body":
        path = tmp_path / "body.md"
        path.write_text(body)
        args = ["--body-file", str(path), "--row", ITEM]
    else:
        db = _item_db(tmp_path, {**ITEM_PASS, "body_md": body})
        args = ["--item", ITEM, "--db", str(db)]
    code, out, err = _lint_item(capsys, *args)
    if kind == "unquoted":
        assert code == 1 and "requires a verbatim quote" in err, "unquoted persistence was admitted"
    elif kind in ("malformed", "duplicate"):
        assert code == 1 and f"contract_block_malformed {ITEM}" in err
    elif kind == "missing" and mode == "body":
        assert code == 1 and f"contract_block_missing {ITEM}" in err
    else:
        assert code == 0 and err == "", (out, err)


def _contract_body(row=ITEM, **values):
    fields = dict(
        INTENT="MECHANICAL",
        ORIGIN='verbatim-Andrew "Keep existing behavior" (2026-09-02)',
        GOAL="RELIABILITY — retain admission",
        OUTCOME="Existing behavior remains unchanged",
        QUESTIONS="none", DECISIONS="none yet",
    )
    fields.update(values)
    return f"**{row}**\ncontract: v3\n" + "".join(f"{k}: {v}\n" for k, v in fields.items())


def _contract_db(tmp_path, *bodies, **fields):
    return _item_db(tmp_path, *[
        {**ITEM_PASS, "title": "Retain admission", "body_md": body,
         "acceptance": "Observable admission stays unchanged", **fields}
        for body in bodies
    ])


def _strict(capsys, db, *flags):
    return _lint_item(capsys, "--item", ITEM, "--db", str(db), "--at-chart", *flags)


def _ready_cli(db, *flags, script=None):
    script = script or ROOT / "skills/session-handoff/readiness_gate.py"
    return subprocess.run(
        [sys.executable, str(script), "check", "--item", ITEM, "--db", str(db), *flags],
        text=True, capture_output=True, timeout=30,
    )


def test_current_contract_passes_both_readonly(tmp_path, capsys):
    db = _contract_db(tmp_path, _contract_body())
    before = _digest(db)
    scratch = tmp_path / "scratch"
    code, out, err = _strict(capsys, db, "--scratch", str(scratch))
    assert code == 0, err
    assert "CERTIFIED" not in out
    artifact = _record(_single_record(scratch))
    assert artifact["verdict"] == "pass"
    assert "contract: v3" in out and "n/a" not in out
    assert "v3" in artifact["contract"] and "n/a" not in artifact["contract"]
    ready = _ready_cli(db)
    assert ready.returncode == 0, ready.stdout + ready.stderr
    assert ready.stdout.startswith("READY\n")
    assert _digest(db) == before, "admission wrote to its source"


@pytest.mark.parametrize("form", ["origin", "duplicate", "wrong-row", "absent"])
def test_current_contract_shape_refuses_both(tmp_path, capsys, form):
    body = _contract_body()
    expected = "contract_block_malformed"
    if form == "origin":
        body = "\n".join(line for line in body.splitlines() if not line.startswith("ORIGIN:"))
    elif form == "duplicate":
        body += "\n" + body
    elif form == "wrong-row":
        body = body.replace(f"**{ITEM}**", "**OTHER**")
    else:
        body = "No contract here."
    db = _contract_db(tmp_path, body)
    code, _, err = _strict(capsys, db)
    assert code == 1 and expected in err, err
    ready = _ready_cli(db)
    assert ready.returncode == 1 and "could not parse" in ready.stdout, ready.stdout
    if form == "origin":
        assert "expected ORIGIN line" in err and "expected ORIGIN line" in ready.stdout


def test_newest_malformed_contract_never_falls_back(tmp_path, capsys):
    body = _contract_body()
    broken = "\n".join(line for line in body.splitlines() if not line.startswith("ORIGIN:"))
    db = _contract_db(tmp_path, body, broken)
    code, _, err = _strict(capsys, db)
    assert code == 1 and "expected ORIGIN line" in err, err
    ready = _ready_cli(db)
    assert ready.returncode == 1 and "expected ORIGIN line" in ready.stdout, ready.stdout


@pytest.mark.parametrize("source", ["missing-db", "corrupt-db", "missing-item", "missing-spec", "unreadable-spec"])
def test_contract_source_refuses_without_creating_database(tmp_path, capsys, source):
    db = tmp_path / "absent.db"
    expected = "lint_item_ledger_unreadable"
    if source == "corrupt-db":
        db.write_bytes(b"not sqlite")
    elif source in ("missing-item", "missing-spec"):
        db = _item_db(tmp_path)
        expected = "lint_item_no_spec"
        if source == "missing-item":
            expected = "lint_item_absent"
            open_ledger, _ = _ledger_modules()
            db = tmp_path / "empty.db"
            with open_ledger(db):
                pass
    elif source == "unreadable-spec":
        db = _item_db(tmp_path, {k: v for k, v in ITEM_PASS.items() if k != "size"})
        expected = "lint_item_spec_unreadable"
    existed = db.exists()
    code, _, err = _strict(capsys, db)
    assert code == 2 and expected in err, err
    ready = _ready_cli(db)
    assert ready.returncode == 1 and expected in ready.stdout, ready.stdout
    assert db.exists() == existed


@pytest.mark.parametrize("field", ["title", "body_md", "acceptance"])
def test_ledger_readiness_scans_complete_scope(tmp_path, field):
    body = _contract_body()
    fields = {field: body + "\nSensitive credential work" if field == "body_md" else "credential work"}
    db = _contract_db(tmp_path, fields.pop("body_md", body), **fields)
    result = _ready_cli(db)
    assert result.returncode == 1 and "condition 4" in result.stdout, result.stdout


@pytest.mark.parametrize("intent,origin,goal,reason", [
    ("CONFIRMED", "AI-inferred(from existing behavior)", "RELIABILITY", "AI-inferred is forbidden"),
    ("MECHANICAL", 'structured-election(AskUserQuestion) — elected "A" · "desc" · 2026-09-30 · rejected: "B"',
     "RELIABILITY", "structured-election record is malformed"),
    ("MECHANICAL", "AI-inferred(from existing behavior)", "BAU", "GOAL does not start"),
    ("MECHANICAL", "person-in-seat(judged)", "RELIABILITY", "none of the valid ORIGIN forms"),
    ("MECHANICAL", 'verbatim-Other "Keep behavior" (2026-09-02)', "RELIABILITY", "configured person"),
])
def test_chart_value_policy_on_body_and_ledger(tmp_path, capsys, intent, origin, goal, reason):
    body = _contract_body(INTENT=intent, ORIGIN=origin, GOAL=goal)
    assert reason in LINT.lint_contract_body(ITEM, body)
    db = _contract_db(tmp_path, body)
    code, _, err = _strict(capsys, db)
    assert code == 1 and reason in err, err


@pytest.mark.parametrize("intent", ["UNRESOLVED", "MECHANICAL", "BOUNDED_EXPERIMENT"])
def test_nonconfirming_inference_remains_chartable(tmp_path, capsys, intent):
    body = _contract_body(INTENT=intent, ORIGIN="AI-inferred(from existing behavior)")
    assert LINT.lint_contract_body(ITEM, body) is None
    db = _contract_db(tmp_path, body)
    code, _, err = _strict(capsys, db)
    assert code == 0, err
    assert _ready_cli(db).returncode == 1, "chart grammar became readiness certification"


def test_deterministic_artifact_is_not_certification(tmp_path, capsys):
    db = _contract_db(tmp_path, _contract_body())
    scratch = tmp_path / "artifacts"
    code, _, err = _strict(capsys, db, "--scratch", str(scratch))
    assert code == 0, err
    [path] = list(scratch.iterdir())
    assert json.loads(path.read_text())["verdict"] == "pass", "deterministic lint certified"


@pytest.mark.parametrize("flags", [["--sot", "old.md"], ["--at-chart", "old.md", "--queue", "A"]])
def test_retired_contract_source_flags_refuse(flags):
    result = subprocess.run([sys.executable, str(SCRIPT), *flags], capture_output=True, text=True)
    assert result.returncode == 2 and "error:" in result.stderr
    help_result = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True,
    )
    assert "--sot" not in help_result.stdout and "--queue" not in help_result.stdout


def test_ambiguous_spec_tag_refuses():
    text = _contract_body() + "\nTAG: BAU — one\nTAG: GROWTH — another\n"
    reason = LINT.lint_contract_body(ITEM, text)
    assert reason is not None and "ambiguous TAG" in reason, "ambiguous TAG was admitted"


def test_contract_admission_without_markdown_modules(tmp_path):
    import shutil

    tree = tmp_path / "tree"
    shutil.copytree(ROOT, tree, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
    lib = tree / "skills/_lib"
    (lib / "sot_rows.py").rename(lib / "sot_rows.unavailable")
    (lib / "sot_events").rename(lib / "sot_events.unavailable")
    db = _contract_db(tmp_path, _contract_body())
    lint = subprocess.run(
        [sys.executable, str(tree / "skills/orchestrate/pre_seat_lint.py"),
         "--item", ITEM, "--db", str(db), "--at-chart"],
        text=True, capture_output=True, timeout=30,
    )
    assert lint.returncode == 0, lint.stdout + lint.stderr
    ready = _ready_cli(db, script=tree / "skills/session-handoff/readiness_gate.py")
    assert ready.returncode == 0, ready.stdout + ready.stderr
