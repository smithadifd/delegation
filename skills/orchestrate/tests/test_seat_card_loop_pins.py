"""Pins on seats files that loop tests used to carry.

Each test here asserts what a loop test asserted before the seats references
moved: a seats file is the subject (a seat card's text, or the design lint's
verdict on a seats file), so the test lives with the seats. Shared values (the
brief template, the fix-round scope line, the citation resolver, the SoT
end-to-end ban list, the design lint test's checker rule and full block) are
loaded from the loop tests that own them, never copied.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CARDS = ROOT / "skills" / "orchestrate" / "references" / "seat-cards"
ROLL_REL = "skills/orchestrate/references/seat-cards/roll.md"
SWEEP = CARDS / "merge-sweep.md"
ROLL_CLOSE = CARDS / "roll-close.md"
CHART_CARD = CARDS / "chart.md"
CLOSE_RECEIPT = ROOT / "skills" / "session-handoff" / "references" / "close-receipt.md"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


BRIEF = _load(
    "mk_builder_brief_test_seat_card_loop_pins",
    ROOT / "scripts" / "tests" / "test_mk_builder_brief.py",
)
CITES = _load(
    "reference_citations_test_seat_card_loop_pins",
    ROOT / "skills" / "orchestrate" / "tests" / "test_reference_citations_resolve.py",
)
CLOSE = _load(
    "sectioned_close_test_seat_card_loop_pins",
    ROOT / "skills" / "session-handoff" / "tests" / "test_sectioned_close_chapters.py",
)
DESIGN = _load(
    "pre_seat_lint_design_test_seat_card_loop_pins",
    ROOT / "skills" / "orchestrate" / "tests" / "test_pre_seat_lint_design.py",
)
ROW = _load(
    "row_item_test_seat_card_loop_pins",
    ROOT / "scripts" / "tests" / "test_row_item.py",
)
LAUNCH_SEAT = ROOT / "scripts/launch-seat.sh"


def _flat(path: Path) -> str:
    return re.sub(r"\s+", " ", path.read_text(encoding="utf-8"))


def test_roll_card_renders_the_envelope_instead_of_pasting_it():
    """The template is the only copy of the brief's fixed text; the card points at the renderer."""
    card = (ROOT / ROLL_REL).read_text(encoding="utf-8")
    template = BRIEF.TEMPLATE.read_text(encoding="utf-8")
    assert "`scripts/mk-builder-brief.py`" in card
    assert "never paste the envelope by hand" in card
    for fixed in (
        "You are a builder working ONLY inside your worktree",
        BRIEF.FIX_SCOPE,
        "Every builder brief that adds or relies on tests carries this mutation clause",
    ):
        assert fixed in template, f"template lost its fixed text: {fixed}"
        assert fixed not in card, f"roll.md still pastes the template's fixed text: {fixed}"


def test_resolver_sees_the_cross_card_citation_into_roll_close():
    seen = {
        (where.split(":", 1)[0], target.name, cited.split(";")[0].split(".")[0])
        for path in CITES.scope_files()
        for where, target, cited in CITES.citations(path)
    }
    assert (
        "skills/orchestrate/references/seat-cards/merge-sweep.md",
        "roll-close.md",
        "Close receipt",
    ) in seen


def test_roll_core_jit_cites_resolve():
    # The ROLL core's JIT lines are citations too: a renamed JIT heading fails
    # the resolver in the loop test.
    resolved = {
        (where.split(":", 1)[0], target.name, CITES._heading(target, cited))
        for path in CITES.scope_files()
        for where, target, cited in CITES.citations(path)
    }
    core = "skills/orchestrate/references/seat-cards/roll.md"
    for name, heading in (
        ("roll-wrap.md", "Stop rules"),
        ("roll-retire.md", "Retirement"),
        ("roll-close.md", "Close receipt"),
    ):
        assert (core, name, heading) in resolved, (name, heading)


def test_chart_card_requires_binding_constraint_line():
    text = CHART_CARD.read_text(encoding="utf-8")
    assert (
        "The launching brief MUST contain a `BINDING CONSTRAINT:` line. Empty is allowed\n"
        "only as `BINDING CONSTRAINT: none named`."
    ) in text
    assert "A\nbrief without this line is malformed" in text


def test_chart_card_names_director_scratch_line():
    text = CHART_CARD.read_text(encoding="utf-8")
    assert "Director scratch: <absolute path>" in text


def test_merge_sweep_card_never_reads_the_sot_end_to_end():
    normalized = _flat(SWEEP).lower()
    for instruction in CLOSE.SOT_END_TO_END_FORBIDDEN:
        assert instruction not in normalized


def test_merge_sweep_card_names_the_shared_cli():
    assert "sot_rows.py" in SWEEP.read_text()


def test_default_close_shape_is_one_close_process_on_seat_cards():
    expected = "scripts/launch-seat.sh launch --kind CLOSE"
    text = _flat(ROLL_CLOSE)
    assert expected in text, f"{ROLL_CLOSE.name} must launch the default close with --kind CLOSE"
    assert "/session-handoff --write" in text
    assert "own delivery" in text
    sweep = _flat(SWEEP)
    assert "full absolute command form in `skills/orchestrate/references/seat-cards/roll-close.md`" in sweep
    assert "/session-handoff --write" in sweep
    assert "own delivery" in sweep


def test_close_receipt_text_matches_the_roll_close_card_parity():
    # The card still carries its own copy of the contract sentences; the loop's
    # reference holds the same text. Both must say the same until the card cites it.
    sentences = (
        "That process invokes `/session-handoff --write`, runs the full ritual by chapter, "
        "writes one canonical stamp, runs every rail and map check, publishes or records the "
        "continuation no-op, and performs its own delivery.",
        "The ROLL and close seat never hand-stamp.",
    )
    for path in (ROLL_CLOSE, CLOSE_RECEIPT):
        text = _flat(path)
        for sentence in sentences:
            assert sentence in text, f"{path.name} lost: {sentence}"


def test_cards_name_the_runners_store():
    """The ROLL card and the packet template say only what the reader refuses."""
    references = ROOT / "skills" / "orchestrate" / "references"
    roll = (references / "seat-cards" / "roll.md").read_text(encoding="utf-8")
    packet = (references / "handoff-packet-template.md").read_text(encoding="utf-8")
    for text in (roll, packet):
        assert "<scratch>/receipts" in text
        assert "a lane-writable root it can name" in text
        assert "never a copy or hand-built one" in text
    for text in (roll, packet):
        for stale in ("--receipts DIR", "fresh receipts", "installed copy still says",
                      "refuses a lane-writable store", "a store a lane could write"):
            assert stale not in text, stale


def test_the_registered_packet_writer_name_is_a_design_trigger():
    token = "skills/orchestrate/packet_writer.py"
    text = f"Collision group: {token} here"
    assert DESIGN.DB.trigger_matches(text) == [(token, token)], token
    assert DESIGN.DB.design_refusal("R1", text) == "design_block_missing: R1"


def test_the_checker_rule_selects_the_stamp_lint():
    path = "skills/_lib/stamp_lint.py"
    tracked = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--", path],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert tracked == [path]
    assert DESIGN._rule_selects(path)
    patterns = DESIGN.DB.trigger_patterns()
    assert DESIGN.DB.token_triggers(path, patterns) == "skills/**/*lint*.py"
    text = f"Collision group: {path}."
    assert DESIGN.DB.design_refusal("R1", text) == "design_block_missing: R1"
    assert DESIGN.DB.design_refusal("R1", text + "\n\n" + DESIGN.FULL_BLOCK) is None


def launch_seat_ensure_calls() -> list[list[str]]:
    """Every ``launch_rows_run ensure ...`` call in scripts/launch-seat.sh, as its words after
    ``launch_rows_run``."""
    calls = []
    for line in LAUNCH_SEAT.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("launch_rows_run ensure "):
            calls.append(shlex.split(line, comments=True)[1:])
    return calls


def launch_seat_ensure_calls_by_function() -> dict[str, list[list[str]]]:
    """Every ``launch_rows_run ensure ...`` call in scripts/launch-seat.sh, as its words after
    ``launch_rows_run``, keyed by the shell function (a ``name() {`` line at column 0) that holds
    it."""
    calls: dict[str, list[list[str]]] = {}
    function = ""
    for line in LAUNCH_SEAT.read_text(encoding="utf-8").splitlines():
        head = line.rstrip()
        if head.endswith("() {") and not line[:1].isspace():
            function = head[: -len("() {")]
        if line.strip().startswith("launch_rows_run ensure "):
            calls.setdefault(function, []).append(shlex.split(line, comments=True)[1:])
    return calls


def test_ensure_calls_match_row_source_contract():
    by_function = launch_seat_ensure_calls_by_function()
    expected = ["claim_launch_rows", "continue_launch_items", "preflight_launch_rows"]
    assert sorted(by_function) == expected, f"expected one ensure call in each of {expected} in {LAUNCH_SEAT}, found {by_function}"
    for function, found in by_function.items():
        assert len(found) == 1, f"expected one ensure call in {function}, found {found}"
    assert len(launch_seat_ensure_calls()) == 3, launch_seat_ensure_calls()
    calls = {
        "check": by_function["preflight_launch_rows"][0],
        "mint": by_function["claim_launch_rows"][0],
        "continuation": by_function["continue_launch_items"][0],
    }
    assert "--check" in calls["check"], calls
    assert "--check" not in calls["mint"] and "--check" not in calls["continuation"], calls
    for name, words in calls.items():
        expected = ROW.ROW_ENSURE_WORDS
        if name == "check":
            expected = [*expected, "--check"]
        assert words == expected, f"{name} ensure differs from the row source contract"


def dry_run_env(tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    called = tmp_path / "called"
    for name in ("cmux", "claude", "pgrep", "omp"):
        executable = fake_bin / name
        executable.write_text(f"#!/bin/sh\necho {name} >> {shlex.quote(str(called))}\nexit 97\n")
        executable.chmod(0o755)
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"),
               PATH=f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    for key in ("LEDGER_DB", "CLEANUP_SEAT", "CLEANUP_ITEMS_REGISTRY"):
        env.pop(key, None)
    return env, called


def test_judgment_start_lines(tmp_path, pool_environment):
    env, called = dry_run_env(tmp_path)
    env["XDG_CONFIG_HOME"] = str(pool_environment)
    brief = tmp_path / "judgment-brief.md"
    brief.write_text("judgment brief\n")
    scratch = tmp_path / "judgment-continuation"
    scratch.mkdir()
    packet = scratch / "handoff-judgment.txt"
    packet.write_text("continuation brief\n")
    # The continuation chooses the ROLL card from its prior launch.
    (scratch / "seat-lifecycle.tsv").write_text(
        f"2026-11-02T00:00:00Z\tlaunch\tjudgment\tomp\t{ROOT}\tworkspace:7001\t-\t7001\tworkspace\t-\t-\t-\t-\n")
    (scratch / "launch-ledger.tsv").write_text(
        f"2026-11-02T00:00:00Z\tROLL\tomp\tp/m\thigh\t{ROOT}\t{brief}\tworkspace:7001\t7001\tlaunched\t-\t-\n")
    for kind in ("CHART", "ROLL", "MERGE", "SWEEP", "continuation"):
        result = subprocess.run(
            [LAUNCH_SEAT, "--kind", kind, "--harness", "omp", "--model", "p/m", "--thinking", "high",
             "--cwd", ROOT, "--brief", packet if kind == "continuation" else brief,
             "--scratch", tmp_path / f"judgment-{kind}", "--name", f"judgment-{kind}", "--dry-run", "--no-census"],
            text=True, capture_output=True, env=env)
        assert result.returncode == 0, result.stderr
        starts = [line for line in result.stdout.splitlines() if line.startswith("omp ")]
        assert starts == [f"omp --cwd {ROOT} --model p/m --thinking high"], kind
    assert not called.exists()


def test_default_close_launch_is_dry_run_safe_with_fake_tools(tmp_path):
    env, called = dry_run_env(tmp_path)
    config = Path(env["XDG_CONFIG_HOME"]) / "harness-core"
    config.mkdir(parents=True)
    (config / "session-launch.json").write_text(json.dumps({"launcher": str(LAUNCH_SEAT)}))
    brief = tmp_path / "handoff-close.txt"
    brief.write_text("/session-handoff --write\n")
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    result = subprocess.run(
        [ROOT / "scripts/session-launch.sh", "close", "R1", "--harness", "claude",
         "--model", "claude-opus-5-5", "--effort", "high", "--cwd", worktree, "--brief", brief,
         "--scratch", tmp_path / "scratch", "--name", "close-default", "--cmux", "cmux",
         "--pgrep", "pgrep", "--dry-run", "--no-census", "--no-watch"],
        text=True, capture_output=True, env=env)
    assert result.returncode == 0, result.stderr
    documented_kind = re.search(r"you are the ([A-Za-z]+) seat", result.stdout.replace("\\ ", " "))
    assert documented_kind is not None
    assert documented_kind.group(1) == "CLOSE"
    start_lines = [
        line for line in result.stdout.splitlines() if line.startswith("claude ")
    ]
    assert len(start_lines) == 1, (
        f"expected exactly one Claude start line; stdout={result.stdout!r}"
    )
    assert shlex.split(start_lines[0]) == [
        "claude",
        "--model",
        "claude-opus-5-5",
        "--name",
        "close-default",
        "--effort",
        "high",
    ], "default CLOSE launch must render its exact Claude argv"
    assert "you are the CLOSE seat" in result.stdout.replace("\\ ", " ")
    assert "director.md" in result.stdout
    assert not called.exists(), "dry-run must not invoke cmux, claude, or pgrep"
