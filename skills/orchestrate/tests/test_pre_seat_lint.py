"""CW14 regression coverage for the callable pre-seat contract lint."""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import textwrap
import unicodedata
from pathlib import Path
import shutil

import pytest

from skills.orchestrate.pre_seat_lint import (
    CLASSIFIER_OUTPUT_MAX_BYTES,
    Candidate,
    INTENTS,
    LintError,
    TAGS,
    _REDACTED_ENUMS,
    _REDACTED_TOKENS,
    _normalize_for_leak_check,
    _raise_if_redaction_leak,
    build_prompt,
    load_contract_enums,
    redact_candidate,
    resolve_drift_targets,
)

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "skills" / "orchestrate" / "pre_seat_lint.py"
SPEC = importlib.util.spec_from_file_location("pre_seat_lint", SCRIPT)
assert SPEC and SPEC.loader
LINT = importlib.util.module_from_spec(SPEC)
sys.modules["pre_seat_lint"] = LINT
SPEC.loader.exec_module(LINT)

CONFORMING_A1_SHA256 = (
    "990c40c6717b13c6e761845b9babba45ea87bb04aa79df046bef3d969cfd7cd1"
)
CAPTURED_CLASSIFIER_OUTPUT = """=== run 2026-09-21T23:31:15Z stdout ===
```
INTENT: MECHANICAL
INTENT reasoning: Both origin halves are explicitly "retrofits of behaviour this file already advertises" — the file's advertised contract (normalized refusal + written artifact) is the baseline, and the fix normalizes two abnormal paths that violate it. This is a classic retrofit of existing confirmed behavior, matching the MECHANICAL definition exactly.
TAG: BAU
TAG reasoning: The GOAL is RELIABILITY, not GROWTH. The work is a bugfix that restores the fail-closed gate to its advertised contract by fixing two abnormal error paths — purely maintenance of existing working behavior, not a new capability or outcome movement.
```
=== exit 0 ===
"""
CAPTURED_CLASSIFIER_OUTPUT_DD17 = """=== run 2026-09-21T23:49:14Z stdout ===
```
INTENT: MECHANICAL
INTENT reasoning: The row brings the test assertions of a made-up module, `label_table.py`, back in line with its documented contract. The QUESTIONS section shows that a default was declared for "fix the tests or the table?"; nothing blocks this. The tests were asserting behavior that the table's own documented order contradicts—fixing them is a retrofit of existing behavior, not a new surface of the label printer.
TAG: BAU
TAG reasoning: This is a bugfix/retrofit of test assertions to resolve a rail defect (phantom reds in foundry-worktree cwds). The GOAL explicitly names RELIABILITY, not a ranked outcome or INVEST tier advancement.
```
=== exit 0 ===
"""
CAPTURED_CLASSIFIER_OUTPUT_DU173 = """```
INTENT: CONFIRMED
INTENT reasoning: Structured-election origin fully auditable and content-specifying — all five fields recorded (a made-up option "Print every label" with full description, question, date, rejected alternatives); the elected option names materially different scope/shape than the alternatives. The elected answer settles the row.

TAG: GROWTH
TAG reasoning: New onboarding installation infrastructure (install.sh --loop mechanism, portable exclusion, non-destructive migration). The GOAL cites "the onboarding brief" as the strategic outcome being advanced — the loop and leaf skills installed, verified, and standalone.
```
"""
VALID_DERIVATION = (
    "INTENT: MECHANICAL\n"
    "INTENT reasoning: r1\n"
    "TAG: BAU\n"
    "TAG reasoning: r2"
)
OTHER_DERIVATION = (
    "INTENT: CONFIRMED\n"
    "INTENT reasoning: q1\n"
    "TAG: GROWTH\n"
    "TAG reasoning: q2"
)


@pytest.mark.parametrize("fenced", [False, True], ids=["bare", "fenced"])
@pytest.mark.parametrize("line_ending", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(
    ("body", "accepted"),
    [
        pytest.param(VALID_DERIVATION, True, id="four-lines"),
        pytest.param(VALID_DERIVATION + "\n", True, id="terminal-newline"),
        pytest.param(VALID_DERIVATION.replace("\nTAG:", "\n\nTAG:"), True, id="empty-separator"),
        pytest.param(VALID_DERIVATION.replace("\nTAG:", "\n \t\nTAG:"), True, id="whitespace-separator"),
        pytest.param(VALID_DERIVATION.replace("\nTAG:", "\n\n\nTAG:"), False, id="double-separator"),
        pytest.param(VALID_DERIVATION.replace("\nINTENT reasoning:", "\n\nINTENT reasoning:"), False, id="blank-after-intent"),
        pytest.param(VALID_DERIVATION.replace("\nTAG reasoning:", "\n\nTAG reasoning:"), False, id="blank-after-tag"),
        pytest.param("  " + VALID_DERIVATION, False, id="indented-intent"),
        pytest.param(VALID_DERIVATION.replace("\nTAG:", "\n  TAG:"), False, id="indented-tag"),
        pytest.param("\n" + VALID_DERIVATION, False, id="blank-before"),
        pytest.param(VALID_DERIVATION + "\n\n", False, id="blank-after"),
        pytest.param("\n\n" + VALID_DERIVATION, False, id="two-blanks-before"),
        pytest.param(VALID_DERIVATION.replace("\nTAG:", "\n\u00a0\nTAG:"), False, id="nbsp-separator"),
        pytest.param(VALID_DERIVATION.replace("\nTAG:", "\n\u2028\nTAG:"), False, id="line-separator"),
        pytest.param(VALID_DERIVATION.replace("\nTAG:", "\nextra prose\nTAG:"), False, id="extra-prose"),
    ],
)
def test_derivation_shape(
    body: str, accepted: bool, line_ending: str, fenced: bool
) -> None:
    candidate = body.replace("\n", line_ending)
    if fenced:
        closing_gap = "" if candidate.endswith(line_ending) else line_ending
        candidate = f"```{line_ending}{candidate}{closing_gap}```"
    if accepted:
        derivation = LINT.parse_derivation(candidate)
        assert (derivation.intent, derivation.tag) == ("MECHANICAL", "BAU")
        assert derivation.raw == VALID_DERIVATION
    else:
        with pytest.raises(LINT.LintError) as exc:
            LINT.parse_derivation(candidate)
        assert str(exc.value) == "classifier returned malformed or non-unique output"


@pytest.mark.parametrize("fenced", [False, True], ids=["bare", "fenced"])
def test_captured_blank_separator_normalizes(fenced: bool) -> None:
    output = CAPTURED_CLASSIFIER_OUTPUT_DU173
    if not fenced:
        output = output.removeprefix("```\n").removesuffix("```\n")

    derivation = LINT.parse_derivation(output)

    assert (derivation.intent, derivation.tag) == ("CONFIRMED", "GROWTH")
    assert derivation.raw == (
        CAPTURED_CLASSIFIER_OUTPUT_DU173.strip()
        .removeprefix("```\n")
        .removesuffix("\n```")
        .replace("\n\nTAG:", "\nTAG:")
    )


def test_blank_separator_does_not_hide_conflicting_blocks() -> None:
    with_blank = VALID_DERIVATION.replace("\nTAG:", "\n\nTAG:")
    output = "```\n" + with_blank + "\n```\n```\n" + OTHER_DERIVATION + "\n```"

    with pytest.raises(LINT.LintError) as exc:
        LINT.parse_derivation(output)
    assert str(exc.value) == "classifier returned malformed or non-unique output"


def _sot(rows: list[tuple[str, str, str]]) -> str:
    table = [
        "| # | Item | Who | Size | Source | Constraints / gate |",
        "|---|---|---|---|---|---|",
    ]
    contracts: list[str] = []
    for row, intent, tag in rows:
        table.append(
            f"| {row} | Item {row} | agent | S | elected source | "
            f"**full** (MC-2 — fixture). TAG: {tag} — ranked outcome #1 |"
        )
        contracts.extend(
            [
                "",
                f"**{row}**",
                "contract: v3",
                f"INTENT: {intent}",
                f'ORIGIN: verbatim-Andrew "Build {row} exactly this way" (fixture)',
                "GOAL: GROWTH — ranked outcome #1",
                f"OUTCOME: {row} has the elected behavior ⊢ runnable (fixture)",
                "QUESTIONS: none",
                "DECISIONS: none yet",
            ]
        )
    return "\n".join(table + contracts) + "\n"


def _standard(path: Path) -> None:
    path.write_text(
        "# Standard\n\n"
        "## v3 — the intent half (2026-07-21)\n\n"
        "CONFIRMED means Andrew's quoted or structured election.\n"
        "MECHANICAL means no new judgment. BOUNDED_EXPERIMENT has a cap.\n"
        "UNRESOLVED means a trigger lacks a settling origin.\n\n"
        "## Later section\n",
        encoding="utf-8",
    )


def _classifier(path: Path) -> None:
    path.write_text(
        """#!/usr/bin/env python3
import os
import pathlib
import sys

prompt = sys.stdin.read()
mode = sys.argv[1]
counter = os.environ.get("LINT_COUNTER")
if counter:
    target = pathlib.Path(counter)
    current = int(target.read_text() or "0") if target.exists() else 0
    target.write_text(str(current + 1))
prompt_dir = os.environ.get("LINT_PROMPT_DIR")
if prompt_dir:
    log = pathlib.Path(prompt_dir)
    log.mkdir(exist_ok=True)
    (log / f"{len(list(log.iterdir())) + 1}.txt").write_text(prompt)

row = next(line.rsplit(" ", 1)[-1].rstrip(".") for line in prompt.splitlines()
           if line.startswith("You are running the closed-input contract lint for row "))
mapping = {
    "clean": {"A1": ("CONFIRMED", "GROWTH"), "A2": ("MECHANICAL", "BAU"), "R1": ("CONFIRMED", "RECORDS"), "T1": ("CONFIRMED", "RECORDS"), "S1": ("CONFIRMED", "RECORDS"), "EK68": ("CONFIRMED", "BAU")},
    "dispute": {"A1": ("MECHANICAL", "BAU"), "R1": ("CONFIRMED", "RECORDS"), "T1": ("CONFIRMED", "RECORDS"), "S1": ("CONFIRMED", "RECORDS")},
    "unresolved": {"A1": ("UNRESOLVED", "RECORDS")},
    "experiment": {"A1": ("BOUNDED_EXPERIMENT", "RECORDS")},
}
intent, tag = mapping[mode][row]
print(f"INTENT: {intent}")
print(f"INTENT reasoning: fixture derivation for {row}")
print(f"TAG: {tag}")
print(f"TAG reasoning: fixture tag evidence for {row}")
""",
        encoding="utf-8",
    )


def _spec_db(path: Path, row: str) -> Path:
    LINT._row_item_module()
    from ledger.store import open_ledger
    from ledger.verbs.spec import set_spec

    db = path.with_suffix(".db")
    with open_ledger(db) as lg:
        if lg.item(row) is None:
            lg.append(kind="item.created", item_id=row, idempotency_key=f"fixture:{row}",
                      payload={"type": "ticket", "title": "Contract fixture"})
        set_spec(lg, row, {"title": "Contract fixture", "body_md": path.read_text(),
                           "size": "S", "merge_class": "MC-2"})
    return db


def _run(
    sot: Path,
    scratch: Path,
    standard: Path,
    classifier: Path,
    *,
    queue: str = "A1",
    initial: str = "clean",
    confirm: str = "clean",
    env: dict[str, str] | None = None,
    linter_command: str | None = None,
    timeout: int | None = None,
    enum_reference: Path | None = None,
    drift_standard: Path | None = None,
    script: Path = SCRIPT,
    harness: str | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [
        sys.executable,
        str(script),
        "--item", queue, "--db", str(_spec_db(sot, queue or "invalid")),
        "--classify",
        "--scratch",
        str(scratch),
        "--linter-command",
        linter_command or f"{sys.executable} {classifier} {initial}",
        "--confirm-command",
        f"{sys.executable} {classifier} {confirm}",
    ]
    if enum_reference is not None:
        command.extend(["--enum-reference", str(enum_reference)])
    if drift_standard is not None:
        command.extend(["--standard", str(drift_standard)])
    if timeout is not None:
        command.extend(["--timeout", str(timeout)])
    if harness is not None:
        command.extend(["--harness", harness])
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        check=False,
    )


def _summary_from_stdout(stdout: str) -> dict:
    return json.loads(Path(stdout.strip()).read_text(encoding="utf-8"))


def _summary(proc: subprocess.CompletedProcess[str]) -> dict:
    return _summary_from_stdout(proc.stdout)


def _artifact_from_stdout(stdout: str, row: str) -> dict:
    return next(item for item in _summary_from_stdout(stdout)["rows"] if item["row"] == row)


def _artifact(proc: subprocess.CompletedProcess[str], row: str) -> dict:
    return _artifact_from_stdout(proc.stdout, row)


def _assert_no_artifact(scratch: Path, row: str) -> None:
    assert not list(scratch.glob(f"lint-{row}.*.json"))


@pytest.fixture
def fixture_paths(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path, Path]:
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    sot = tmp_path / "wave.md"
    scratch = tmp_path / "scratch"
    standard = tmp_path / "delegation-loop.md"
    classifier = tmp_path / "classifier.py"
    _standard(standard)
    _classifier(classifier)
    return sot, scratch, standard, classifier


@pytest.mark.parametrize("alias", ["leaf", "ancestor"])
def test_symlinked_scratch_never_replaces_existing_summary(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path, alias: str
) -> None:
    sot, _, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    victim = tmp_path / "victim"
    victim.mkdir()
    if alias == "leaf":
        target_dir = victim
        scratch = tmp_path / "scratch-link"
        scratch.symlink_to(victim, target_is_directory=True)
    else:
        target_dir = victim / "scratch"
        target_dir.mkdir()
        ancestor = tmp_path / "ancestor-link"
        ancestor.symlink_to(victim, target_is_directory=True)
        scratch = ancestor / "scratch"

    existing = target_dir / "lint-summary.json"
    original = b"ORIGINAL-VICTIM-BYTES"
    existing.write_bytes(original)
    inode = existing.stat().st_ino

    proc = _run(
        sot, scratch, standard, classifier, drift_standard=LINT.CONTRACT_ENUMS_PATH
    )

    assert proc.returncode == 0, proc.stderr
    assert existing.read_bytes() == original
    assert existing.stat().st_ino == inode


@pytest.mark.parametrize(
    "config_value",
    [
        pytest.param([], id="top-level-list"),
        pytest.param(
            {
                "delegation_loop_standard": 7,
                "harness_root": {},
            },
            id="numeric-standard",
        ),
        pytest.param(
            {
                "delegation_loop_standard": "delegation-loop.md",
                "harness_root": {"root": 7},
            },
            id="numeric-root",
        ),
    ],
)
def test_wrong_type_config_refuses_without_classifier(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    config_value: object,
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    isolated_script = _isolated_lint(tmp_path, None)
    isolated = isolated_script.parent
    (isolated / "config.json").write_text(
        json.dumps(config_value), encoding="utf-8"
    )
    counter = tmp_path / "classifier-calls"
    env = {**os.environ, "LINT_COUNTER": str(counter)}
    env.pop("HARNESS_ROOT", None)

    proc = _run(
        sot,
        scratch,
        standard,
        classifier,
        env=env,
        script=isolated_script,
    )

    assert proc.returncode == 2, proc.stderr
    assert "contract_enums_unavailable" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert not counter.exists()
    _assert_no_artifact(scratch, "A1")


@pytest.mark.parametrize(
    ("captured", "byte_count"),
    [
        pytest.param(CAPTURED_CLASSIFIER_OUTPUT, 716, id="DD16"),
        pytest.param(CAPTURED_CLASSIFIER_OUTPUT_DD17, 726, id="DD17"),
    ],
)
def test_fenced_output_uses_real_capture_and_preserves_uniqueness(
    captured: str, byte_count: int
) -> None:
    assert len(captured.encode("utf-8")) == byte_count
    derivation = LINT.parse_derivation(captured)
    assert (derivation.intent, derivation.tag) == ("MECHANICAL", "BAU")

    contradictory = (
        captured
        + "\n```text\n"
        + "INTENT: CONFIRMED\n"
        + "INTENT reasoning: contradictory fixture derivation\n"
        + "TAG: GROWTH\n"
        + "TAG reasoning: contradictory fixture tag\n"
        + "```\n"
    )
    with pytest.raises(
        LINT.LintError, match="malformed or non-unique output"
    ):
        LINT.parse_derivation(contradictory)


def test_capture_envelope_must_surround_fenced_derivation() -> None:
    output = (
        "```\n"
        + VALID_DERIVATION
        + "\n```\n"
        + "=== run abc stdout ===\n"
        + "=== exit 0 ===\n"
    )

    with pytest.raises(
        LINT.LintError, match="malformed or non-unique output"
    ):
        LINT.parse_derivation(output)


def test_duplicate_identical_fenced_derivations_certify() -> None:
    fenced = "```\n" + VALID_DERIVATION + "\n```\n"

    derivation = LINT.parse_derivation(fenced + fenced)

    assert (derivation.intent, derivation.tag) == ("MECHANICAL", "BAU")


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(
            "```\n"
            + VALID_DERIVATION
            + "\n```\nFinal answer:\n"
            + OTHER_DERIVATION
            + "\n",
            id="fenced-first",
        ),
        pytest.param(
            "Final answer:\n"
            + OTHER_DERIVATION
            + "\n```\n"
            + VALID_DERIVATION
            + "\n```\n",
            id="unfenced-first",
        ),
        pytest.param(
            "I cannot classify this row.\n"
            "For reference the format is:\n```\n"
            + VALID_DERIVATION
            + "\n```\n",
            id="refusal-with-example",
        ),
    ],
)
def test_fenced_derivation_does_not_hide_non_envelope_text(output: str) -> None:
    with pytest.raises(
        LINT.LintError, match="malformed or non-unique output"
    ):
        LINT.parse_derivation(output)


@pytest.mark.parametrize(
    ("nested_derivation", "ordinary_derivation"),
    [
        pytest.param(
            OTHER_DERIVATION,
            VALID_DERIVATION,
            id="nested-other",
        ),
        pytest.param(
            VALID_DERIVATION,
            OTHER_DERIVATION,
            id="nested-valid",
        ),
    ],
)
def test_nested_fenced_derivation_cannot_hide_contradiction(
    nested_derivation: str, ordinary_derivation: str
) -> None:
    output = (
        "````\n```\n"
        + nested_derivation
        + "\n```\n````\n```\n"
        + ordinary_derivation
        + "\n```\n"
    )

    with pytest.raises(
        LINT.LintError, match="malformed or non-unique output"
    ):
        LINT.parse_derivation(output)


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(
            "```\n" + VALID_DERIVATION + "\n",
            id="missing-close",
        ),
        pytest.param(
            "````\n```\n"
            + VALID_DERIVATION
            + "\n````\n```\n",
            id="overlapping-runs",
        ),
    ],
)
def test_malformed_fence_envelope_fails_closed(output: str) -> None:
    with pytest.raises(
        LINT.LintError, match="malformed or non-unique output"
    ):
        LINT.parse_derivation(output)


def test_contradictory_derivation_split_at_byte_limit_fails_closed() -> None:
    accepted = "```\n" + VALID_DERIVATION + "\n```\n"
    split_index = len(OTHER_DERIVATION) // 2
    padding = " " * (
        CLASSIFIER_OUTPUT_MAX_BYTES - len(accepted) - split_index
    )
    output = accepted + padding + OTHER_DERIVATION

    assert len((accepted + padding + OTHER_DERIVATION[:split_index])) == (
        CLASSIFIER_OUTPUT_MAX_BYTES
    )
    with pytest.raises(
        LINT.LintError, match="malformed or non-unique output"
    ):
        LINT.parse_derivation(output)


def test_classifier_output_beyond_byte_limit_is_not_parsed() -> None:
    prefix = "x" * CLASSIFIER_OUTPUT_MAX_BYTES
    output = prefix + "\n```\n" + VALID_DERIVATION + "\n```\n"

    with pytest.raises(
        LINT.LintError, match="malformed or non-unique output"
    ):
        LINT.parse_derivation(output)


def test_unparseable_output_is_persisted_with_byte_cap(
    fixture_paths: tuple[Path, Path, Path, Path],
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    raw_output = "not a derivation\n" + "é" * CLASSIFIER_OUTPUT_MAX_BYTES
    classifier.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "sys.stdin.read()\n"
        f"sys.stdout.write({raw_output!r})\n",
        encoding="utf-8",
    )

    proc = _run(
        sot,
        scratch,
        standard,
        classifier,
        drift_standard=LINT.CONTRACT_ENUMS_PATH,
    )

    assert proc.returncode == 0, proc.stderr
    artifact = _artifact(proc, "A1")
    expected = (
        raw_output.encode("utf-8")[:CLASSIFIER_OUTPUT_MAX_BYTES]
        .decode("utf-8", errors="ignore")
    )
    assert artifact["verdict"] == "PARKED"
    assert artifact["classifier_output"] == expected
    assert len(artifact["classifier_output"].encode("utf-8")) <= (
        CLASSIFIER_OUTPUT_MAX_BYTES
    )
    summary = _summary(proc)
    assert summary["rows"][0]["classifier_output"] == expected


def test_clean_matching_intent_certifies(
    fixture_paths: tuple[Path, Path, Path, Path]
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")

    proc = _run(
        sot, scratch, standard, classifier, drift_standard=LINT.CONTRACT_ENUMS_PATH
    )

    assert proc.returncode == 0, proc.stderr
    artifact = _artifact(proc, "A1")
    assert artifact["stated"]["intent"] == "CONFIRMED"
    assert artifact["derived"]["intent"] == "CONFIRMED"
    assert artifact["verdict"] == "CERTIFIED"
    assert artifact["confirm"] is None


@pytest.mark.parametrize(
    ("initial", "confirm", "reason_fragment"),
    [
        ("clean", "clean", "fresh INTENT disputed"),
        ("unresolved", "unresolved", "confirm derived UNRESOLVED"),
    ],
)
def test_disputed_or_unresolved_fresh_intent_parks_and_refuses(
    fixture_paths: tuple[Path, Path, Path, Path],
    initial: str,
    confirm: str,
    reason_fragment: str,
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "MECHANICAL", "GROWTH")]), encoding="utf-8")

    proc = _run(
        sot, scratch, standard, classifier, initial=initial, confirm=confirm,
        drift_standard=LINT.CONTRACT_ENUMS_PATH
    )

    assert proc.returncode == 0, proc.stderr
    artifact = _artifact(proc, "A1")
    assert artifact["verdict"] == "PARKED"
    assert reason_fragment in artifact["reason"]
    assert artifact["confirm"]["intent"] in {"CONFIRMED", "UNRESOLVED"}


def test_writes_item_spec_bound_classifier_artifacts(fixture_paths) -> None:
    sot, scratch, standard, classifier = fixture_paths
    for row, intent, tag in [("A2", "MECHANICAL", "BAU"), ("A1", "CONFIRMED", "GROWTH")]:
        sot.write_text(_sot([(row, intent, tag)]), encoding="utf-8")
        proc = _run(sot, scratch, standard, classifier, queue=row,
                    drift_standard=LINT.CONTRACT_ENUMS_PATH)
        assert proc.returncode == 0, proc.stderr
        summary = _summary(proc)
        assert summary["source"]["item_id"] == row
        assert summary["source"]["spec_event_id"] > 0
        assert summary["source"]["source_sha256"]
        assert summary["ordered_candidates"] == [row]
        assert _artifact(proc, row)["source"]["contract_sha256"]


def test_lane_writable_certified_artifacts_never_bypass_classification(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    counter = tmp_path / "count"
    env = {**os.environ, "LINT_COUNTER": str(counter)}

    first = _run(
        sot, scratch, standard, classifier, initial="unresolved", confirm="unresolved",
        env=env, drift_standard=LINT.CONTRACT_ENUMS_PATH,
    )
    assert first.returncode == 0, first.stderr
    artifact_path = next(scratch.glob("lint-A1.*.json"))
    summary_path = Path(first.stdout.strip())
    artifact = _artifact(first, "A1")
    assert artifact["verdict"] == "PARKED"
    assert counter.read_text() == "2"

    artifact["derived"]["intent"] = "CONFIRMED"
    artifact["derived"]["tag"] = "GROWTH"
    artifact["verdict"] = "CERTIFIED"
    artifact["reason"] = ""
    artifact_path.write_text(json.dumps(artifact, indent=2) + "\n")
    summary = _summary(first)
    summary["rows"] = [artifact]
    summary["all_certified"] = True
    summary_path.write_text(json.dumps(summary, indent=2) + "\n")

    second = _run(
        sot, scratch, standard, classifier, initial="unresolved", confirm="unresolved",
        env=env, drift_standard=LINT.CONTRACT_ENUMS_PATH,
    )
    assert second.returncode == 0, second.stderr
    assert counter.read_text() == "4", "edited lint outputs bypassed fresh classification"
    assert _artifact(second, "A1")["verdict"] == "PARKED"
    assert json.loads(artifact_path.read_text())["verdict"] == "CERTIFIED"
    assert json.loads(summary_path.read_text())["all_certified"] is True


def test_stated_unresolved_parks_without_invoking_a_model(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "UNRESOLVED", "RECORDS")]), encoding="utf-8")
    counter = tmp_path / "count"
    env = os.environ.copy()
    env["LINT_COUNTER"] = str(counter)

    proc = _run(
        sot, scratch, standard, classifier, env=env,
        drift_standard=LINT.CONTRACT_ENUMS_PATH
    )

    assert proc.returncode == 0, proc.stderr
    artifact = _artifact(proc, "A1")
    assert artifact["verdict"] == "PARKED"
    assert artifact["derived"] is None
    assert not counter.exists()

def test_bare_ratification_trigger_invokes_confirm_pass(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    # Stated CONFIRMED with bare ratification token "sounds good" in ORIGIN
    table = [
        "| # | Item | Who | Size | Source | Constraints / gate |",
        "|---|---|---|---|---|---|",
        "| R1 | Item R1 | agent | S | elected source | **full** (MC-2 — fixture). TAG: RECORDS — test |",
    ]
    contracts = [
        "",
        "**R1**",
        "contract: v3",
        "INTENT: CONFIRMED",
        'ORIGIN: verbatim-Andrew "sounds good" (reply-1.md)',
        "GOAL: OBLIGATION — ratification test",
        "OUTCOME: behavior ⊢ runnable (fixture)",
        "QUESTIONS: none",
        "DECISIONS: none yet",
    ]
    sot.write_text("\n".join(table + contracts) + "\n", encoding="utf-8")
    counter = tmp_path / "count"
    env = os.environ.copy()
    env["LINT_COUNTER"] = str(counter)

    proc = _run(
        sot, scratch, standard, classifier, queue="R1", env=env,
        drift_standard=LINT.CONTRACT_ENUMS_PATH
    )
    assert proc.returncode == 0, proc.stderr
    # Confirm pass should have run (counter == 2), verifying stated CONFIRMED
    assert counter.read_text() == "2"
    artifact = _artifact(proc, "R1")
    assert artifact["verdict"] == "CERTIFIED"
    assert "ratification-token trigger" in artifact["reason"]


# A ratified brief's must-do, quoted and cited by path with the brief's
# ratification date. Every word, date and path here is invented; the shape is
# what the lint reads.
EK68_ORIGIN = (
    'verbatim-Andrew "Ratify the sample plan; its numbered steps define what '
    'this fixture row covers." '
    "(2026-03-04, `roadmaps/sample-garden-plan-2026-03-04.md` STATUS "
    'RATIFIED; must-do 3: "(c) The gardener\'s almanac lists a late frost, a '
    "thirsty bed and a shady corner. Helpers find it on the north shelf and "
    "follow it until the week ends (the 2026-02-11 note: shade comes before "
    'water). Watering a shaded corner at noon counts as a mistake.")'
)
EK68_BLOCK = [
    "**EK68**",
    "contract: v3",
    "INTENT: CONFIRMED",
    f"ORIGIN: {EK68_ORIGIN}",
    "GOAL: RELIABILITY — every helper reads the same almanac, so no bed is forgotten",
    "OUTCOME: an almanac page (bed, weather, helper) written by one helper is read by "
    "the next and printed by `bed_board.py` under the rain gauge; a page for an "
    "empty bed prints a short note; an old page drops off the board ⊢ runnable",
    "QUESTIONS: Q1 (DEFAULTABLE): which shelf; default the north shelf; reversible",
    "DECISIONS: none yet",
]
EK68_MUST_DO = (
    '"(c) The gardener\'s almanac lists a late frost, a thirsty bed and a shady '
    "corner. Helpers find it on the north shelf and follow it until the week "
    "ends (the 2026-02-11 note: shade comes before water). Watering a shaded "
    'corner at noon counts as a mistake."'
)
RATIFY_QUOTE = (
    '"Ratify the sample plan; its numbered steps define what '
    'this fixture row covers."'
)
# The same ORIGIN with the brief's path removed, and with only a dateless path.
EK68_ORIGIN_NO_PATH = (
    f"verbatim-Andrew {RATIFY_QUOTE} (2026-03-04, STATUS RATIFIED; must-do 3: "
    f"{EK68_MUST_DO})"
)
EK68_ORIGIN_NO_DATE = (
    f"verbatim-Andrew {RATIFY_QUOTE} (`roadmaps/sample-garden-plan.md` "
    f"STATUS RATIFIED; must-do 3: {EK68_MUST_DO})"
)
# The ORIGIN of other rows citing the same two invented briefs.
EK_ORIGINS = {
    "EK66": (
        'verbatim-Andrew "Ratify the sample plan; its numbered steps define what '
        'this fixture row covers." '
        "(2026-03-04, `roadmaps/sample-garden-plan-2026-03-04.md` STATUS "
        'RATIFIED; must-do 1: "Two kinds of bed, side by side. Some beds drink '
        "rain (storms, showers) and some drink from the hose (dry weeks). A "
        "painted stone tells them apart. … For hose beds the smallest can "
        "wins. The gardener's barrel may carry a chalk line; a full pond needs "
        'none."; the open point in the brief: "whether the corner bed drinks '
        'rain or hose water is still unknown")'
    ),
    "EK68": EK68_ORIGIN,
    "EK69": (
        'verbatim-Andrew "Ratify the sample plan; its numbered steps define what '
        'this fixture row covers." '
        "(2026-03-04, `roadmaps/sample-garden-plan-2026-03-04.md` STATUS "
        'RATIFIED; must-do 3: "Watering a shaded corner at noon counts as a '
        "mistake. Each can leaves one chalk mark: bed, helper, rain gauge and "
        'page number.")'
    ),
    "EK84": (
        'verbatim-Andrew "Ratify the sample plan, and start the sample batch after '
        'the list is complete." (2026-03-04, '
        "`roadmaps/sample-shelf-plan-2026-03-04.md` STATUS RATIFIED; must-do "
        '10: "The night warden checks the gate latch (rule 1) and walks the rows '
        "weekly to match the seed labels with the beds (GX2 redrawn); counting "
        'pots by hand ends.")'
    ),
    "EK85": (
        'verbatim-Andrew "Ratify the sample plan, and start the sample batch after '
        'the list is complete." (2026-03-04, '
        "`roadmaps/sample-shelf-plan-2026-03-04.md` STATUS RATIFIED; must-do "
        '5: "Cuttings and odd seeds go on the shelf. `/sprout` labels a pot '
        "rather than a loose jar. `jars/` and `windowsill.md` accept nothing "
        "new; old ones move when handled. Long stories belong on a paper tag "
        'tied to the pot.")'
    ),
}


def _ratification_sot(row: str, block: list[str], tag: str) -> str:
    table = [
        "| # | Item | Who | Size | Source | Constraints / gate |",
        "|---|---|---|---|---|---|",
        f"| {row} | Item {row} | agent | S | elected source | "
        f"**full** (MC-2 — fixture). TAG: {tag} — test |",
    ]
    return "\n".join(table + [""] + block) + "\n"


def _r1_block(origin: str) -> list[str]:
    return [
        "**R1**",
        "contract: v3",
        "INTENT: CONFIRMED",
        f"ORIGIN: {origin}",
        "GOAL: OBLIGATION — ratification test",
        "OUTCOME: behavior ⊢ runnable (fixture)",
        "QUESTIONS: none",
        "DECISIONS: none yet",
    ]


MODEL_POOL_BRIEF = "roadmaps/sample-garden-plan-2026-03-04.md"
MEMORY_BRIEF = "roadmaps/sample-shelf-plan-2026-03-04.md"
STAMP_PAYLOAD = 'Andrew, in session: "Ratify the sample plan."'


def _stamp(
    day: str = "2026-03-04", status: str = "RATIFIED", payload: str = STAMP_PAYLOAD
) -> str:
    """A brief's status line in the one ratification stamp shape."""
    return f"**STATUS: {status} {day}** — {payload}\n"


RATIFIED_STAMP = _stamp()
EK69_EXTRA = (
    "Each can leaves one chalk mark: bed, helper, rain gauge and page number."
)
EK84_MUST_DO = (
    "The night warden checks the gate latch (rule 1) and walks the rows weekly "
    "to match the seed labels with the beds (GX2 redrawn); counting pots by "
    "hand ends."
)
EK85_MUST_DO = (
    "Cuttings and odd seeds go on the shelf. `/sprout` labels a pot rather than "
    "a loose jar. `jars/` and `windowsill.md` accept nothing new; old ones move "
    "when handled. Long stories belong on a paper tag tied to the pot."
)
RULE_SOURCE = "skills/chart-wave/references/02-elicitation-demarcation.md"
RULE_LEAD = "- **A ratified brief mints no new `ORIGIN` form either.**"


def _brief(*must_dos: str) -> str:
    """A ratified brief whose must-dos wrap across lines, as real briefs do."""
    body = "\n".join(
        f"{number}. "
        + textwrap.fill(
            text, width=60, break_on_hyphens=False, break_long_words=False
        )
        for number, text in enumerate(must_dos, 1)
    )
    return "# Brief\n\n" + RATIFIED_STAMP + "\n## Must-dos\n\n" + body + "\n"


def _ratified_repo(root: Path) -> Path:
    """A git repository holding the briefs the charted rows cite."""
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-q", str(root)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    (root / "roadmaps").mkdir(exist_ok=True)
    model_pool = _brief(
        "Two kinds of bed, side by side.",
        "Pools are read live.",
        f"{EK68_MUST_DO[1:-1]} {EK69_EXTRA}",
    )
    (root / MODEL_POOL_BRIEF).write_text(model_pool, encoding="utf-8")
    (root / "roadmaps" / "sample-garden-plan.md").write_text(
        model_pool, encoding="utf-8"
    )
    (root / "roadmaps" / "mirror.md").write_text(model_pool, encoding="utf-8")
    (root / "roadmaps" / "brief.md").write_text(
        _brief("ship it now", EK68_MUST_DO[1:-1]), encoding="utf-8"
    )
    (root / "roadmaps" / "guidance.md").write_text(
        _brief(
            "Guidance lives in `roadmaps/guidance.md` and is read at every seat start."
        ),
        encoding="utf-8",
    )
    memory = _brief(
        *(["Earlier must-do."] * 4), EK85_MUST_DO, *(["Later must-do."] * 4),
        EK84_MUST_DO,
    )
    (root / MEMORY_BRIEF).write_text(memory, encoding="utf-8")
    return root


def _unit_sot(repo: Path) -> Path:
    """A SoT file beside the cited briefs, for calls that read ORIGIN alone."""
    sot = repo / "wave.md"
    sot.write_text("# Wave\n", encoding="utf-8")
    return sot


def _citation_origin(
    *, date: str = "2026-03-04", path: str = MODEL_POOL_BRIEF, extra: str = ""
) -> str:
    """EK68's ORIGIN with its date or path swapped, or more text after the citation."""
    return (
        f"verbatim-Andrew {RATIFY_QUOTE} ({date}, `{path}` STATUS RATIFIED; "
        f"must-do 3: {EK68_MUST_DO}{extra})"
    )


# The day the subprocess ratification cases run on. Pinning it makes every
# subprocess assertion independent of the wall clock and local midnight.
PINNED_TODAY = "2026-11-01"

_CLOCK_PIN = """\
import datetime
import os

_day = os.environ.get("CLOCK_PIN_TODAY")
if _day:
    _real = datetime.date
    _pinned = _real.fromisoformat(_day)

    class _PinnedDate(_real):
        @classmethod
        def today(cls):
            return _pinned

    datetime.date = _PinnedDate
"""


def _clock_pin_env(tmp_path: Path, today: str) -> dict[str, str]:
    """Env for a subprocess whose datetime.date.today() is `today` (a sitecustomize)."""
    pin_dir = tmp_path / "clock-pin"
    pin_dir.mkdir(exist_ok=True)
    (pin_dir / "sitecustomize.py").write_text(_CLOCK_PIN, encoding="utf-8")
    inherited = os.environ.get("PYTHONPATH")
    return {
        "CLOCK_PIN_TODAY": today,
        "PYTHONPATH": f"{pin_dir}{os.pathsep}{inherited}" if inherited else str(pin_dir),
    }


def _run_ratification_case(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    row: str,
    block: list[str],
    tag: str,
    *,
    sot: Path | None = None,
    script: Path = SCRIPT,
    preamble: str = "",
    today: str = PINNED_TODAY,
) -> tuple[dict, str, Path]:
    fixture_sot, scratch, standard, classifier = fixture_paths
    sot = sot or fixture_sot
    sot.write_text(preamble + _ratification_sot(row, block, tag), encoding="utf-8")
    counter = tmp_path / "count"
    prompts = tmp_path / "prompts"
    env = {
        **os.environ,
        "LINT_COUNTER": str(counter),
        "LINT_PROMPT_DIR": str(prompts),
        **_clock_pin_env(tmp_path, today),
    }
    proc = _run(
        sot, scratch, standard, classifier, queue=row, env=env,
        drift_standard=LINT.CONTRACT_ENUMS_PATH,
        enum_reference=LINT.CONTRACT_ENUMS_PATH,
        script=script,
    )
    assert proc.returncode == 0, proc.stderr
    artifact = _artifact(proc, row)
    return artifact, counter.read_text(), prompts


def _ek68_block(origin: str) -> list[str]:
    return [f"ORIGIN: {origin}" if line.startswith("ORIGIN: ") else line for line in EK68_BLOCK]


def test_distinct_ratified_brief_must_do_grants_exemption(tmp_path: Path) -> None:
    repo = _ratified_repo(tmp_path)
    brief = (repo / MODEL_POOL_BRIEF).read_text(encoding="utf-8")
    # The cited file wraps the must-do across lines; only whitespace differs.
    assert EK68_MUST_DO[1:-1] not in brief
    assert _citation_origin() == EK68_ORIGIN
    assert LINT.ratified_brief_refusal(EK68_ORIGIN, repo, _unit_sot(repo)) is None
    assert not LINT.is_bare_ratification_origin(EK68_ORIGIN, repo, _unit_sot(repo))


@pytest.mark.parametrize(
    "brief_text",
    [
        pytest.param(None, id="cited-file-missing"),
        pytest.param(
            "# Brief\n\n" + RATIFIED_STAMP + "\n## Must-dos\n\n"
            "3. The almanac lists nothing and no helper finds it on the north shelf.\n",
            id="quote-not-in-cited-file",
        ),
    ],
)
def test_ratified_brief_citation_needs_the_quote_in_the_cited_file(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    brief_text: str | None,
) -> None:
    repo = _ratified_repo(tmp_path)
    cited = repo / MODEL_POOL_BRIEF
    if brief_text is None:
        cited.unlink()
    else:
        cited.write_text(brief_text, encoding="utf-8")
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU"
    )
    assert calls == "2", "a must-do absent from the cited file skipped the confirm pass"
    assert "ratification-token trigger" in artifact["reason"]


@pytest.mark.parametrize(
    "case",
    [
        "parent-segment",
        "dot-dot-inside-repo",
        "absolute-outside-repo",
        "absolute-inside-repo",
        "home-relative",
        "symlink-out-of-repo",
    ],
)
def test_brief_path_outside_the_repository_gets_no_exemption(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path, case: str
) -> None:
    repo = _ratified_repo(tmp_path / "repo")
    outside = tmp_path / "roadmaps"
    outside.mkdir()
    (outside / "sample-garden-plan-2026-03-04.md").write_bytes(
        (repo / MODEL_POOL_BRIEF).read_bytes()
    )
    (repo / "roadmaps" / "linked.md").symlink_to(
        outside / "sample-garden-plan-2026-03-04.md"
    )
    # A directory literally named "~" inside the repository, so the "~" rule
    # is the only thing refusing the home-relative spelling.
    (repo / "~" / "roadmaps").mkdir(parents=True)
    (repo / "~" / MODEL_POOL_BRIEF).write_bytes((repo / MODEL_POOL_BRIEF).read_bytes())
    path = {
        "parent-segment": f"../{MODEL_POOL_BRIEF}",
        "dot-dot-inside-repo": f"roadmaps/../{MODEL_POOL_BRIEF}",
        "absolute-outside-repo": f"{tmp_path}/{MODEL_POOL_BRIEF}",
        "absolute-inside-repo": f"{repo}/{MODEL_POOL_BRIEF}",
        "home-relative": f"~/{MODEL_POOL_BRIEF}",
        "symlink-out-of-repo": "roadmaps/linked.md",
    }[case]
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", _ek68_block(_citation_origin(path=path)),
        "BAU", sot=repo / "wave.md",
    )
    assert calls == "2", f"a brief path that is not repo-relative was accepted: {path}"
    assert "ratification-token trigger" in artifact["reason"]


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(
            f'; 2026-03-04, `{MEMORY_BRIEF}` STATUS RATIFIED; must-do 5: "{EK85_MUST_DO}"',
            id="two-full-citations",
        ),
        pytest.param(f'; must-do 3 also: "{EK69_EXTRA}"', id="second-must-do-quote"),
        pytest.param("; mirrored in `roadmaps/mirror.md`", id="second-path"),
        pytest.param("; restated 2026-03-05", id="second-date"),
    ],
)
def test_more_than_one_citation_gets_no_exemption(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path, extra: str
) -> None:
    _ratified_repo(tmp_path)
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", _ek68_block(_citation_origin(extra=extra)),
        "BAU",
    )
    assert calls == "2", "an ORIGIN with more than one citation skipped the confirm pass"
    assert "ratification-token trigger" in artifact["reason"]


@pytest.mark.parametrize(
    "origin",
    [
        pytest.param('verbatim-Andrew "lgtm" (2026-10-19)', id="lgtm"),
        pytest.param('verbatim-Andrew "sounds good" (2026-10-19)', id="sounds-good"),
        pytest.param(EK68_ORIGIN_NO_PATH, id="must-do-without-path"),
        pytest.param(EK68_ORIGIN_NO_DATE, id="must-do-without-date"),
        pytest.param(
            'verbatim-Andrew "lgtm" (2026-03-04, '
            "`roadmaps/sample-garden-plan-2026-03-04.md` STATUS RATIFIED)",
            id="token-only-quote-with-path-and-date",
        ),
    ],
)
def test_ratification_without_cited_must_do_still_runs_confirm(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path, origin: str
) -> None:
    _ratified_repo(tmp_path)
    artifact, calls, prompts = _run_ratification_case(
        fixture_paths, tmp_path, "R1", _r1_block(origin), "RECORDS"
    )
    assert calls == "2", "the ratification trigger did not force a confirm pass"
    assert artifact["confirm"]["intent"] == "CONFIRMED"
    assert artifact["verdict"] == "CERTIFIED"
    assert "ratification-token trigger" in artifact["reason"]


def _recorded_rule() -> str:
    bullets = [
        line.strip()
        for line in (ROOT / RULE_SOURCE).read_text(encoding="utf-8").splitlines()
        if line.strip().startswith(RULE_LEAD)
    ]
    assert len(bullets) == 1, bullets
    return bullets[0][2:]


def test_confirm_prompt_carries_the_rule_read_from_its_source(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    _, calls, prompts = _run_ratification_case(
        fixture_paths, tmp_path, "R1", _r1_block('verbatim-Andrew "lgtm" (2026-10-19)'),
        "RECORDS",
    )
    assert calls == "2"
    derive = (prompts / "1.txt").read_text()
    confirm = (prompts / "2.txt").read_text()
    rule = _recorded_rule()
    assert confirm == (
        f"{derive}\n=== RULE ON RATIFIED BRIEFS (recorded in {RULE_SOURCE}) ===\n"
        f"{rule}\n"
    ), "the confirm prompt does not carry the rule as recorded in its source"
    assert rule not in derive


def test_confirm_prompt_carries_no_inlined_election_text(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    _, calls, prompts = _run_ratification_case(
        fixture_paths, tmp_path, "R1", _r1_block('verbatim-Andrew "lgtm" (2026-10-19)'),
        "RECORDS",
    )
    assert calls == "2"
    confirm = (prompts / "2.txt").read_text()
    source = SCRIPT.read_text(encoding="utf-8")
    for attributed in ("ratification confirms the must-dos", "2026-09-28", "STANDING RULE"):
        assert attributed not in confirm, f"confirm prompt carries {attributed!r}"
        assert attributed not in source, f"the lint source inlines {attributed!r}"


def _isolated_lint(tmp_path: Path, rule_file: str | None) -> Path:
    """A copy of the lint whose rule source holds rule_file (absent when None)."""
    root = tmp_path / "toolkit"
    for relative in (
        "skills/orchestrate/pre_seat_lint.py",
        "scripts/row_item.py",
        "scripts/row_close_key.py",
        "skills/session-handoff/readiness_gate.py",
        "skills/session-handoff/origin_write_rail.py",
        "agents/contract-lint.md",
        "skills/chart-wave/references/03-calibration-binding.md",
    ):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / relative).read_bytes())
    shutil.copytree(ROOT / "skills/_lib", root / "skills/_lib",
                    ignore=shutil.ignore_patterns("__pycache__"))
    if rule_file is not None:
        target = root / RULE_SOURCE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rule_file, encoding="utf-8")
    return root / "skills" / "orchestrate" / "pre_seat_lint.py"


def test_confirm_prompt_rule_follows_its_source_file(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    wording = f"{RULE_LEAD} Fixture wording: cite the brief by path and date."
    script = _isolated_lint(tmp_path, f"## Heading\n\n{wording}\n")
    _, calls, prompts = _run_ratification_case(
        fixture_paths, tmp_path, "R1", _r1_block('verbatim-Andrew "lgtm" (2026-10-19)'),
        "RECORDS", script=script,
    )
    assert calls == "2"
    confirm = (prompts / "2.txt").read_text()
    assert confirm.endswith(f"\n{wording[2:]}\n"), "the confirm prompt rule is not read from its source"


@pytest.mark.parametrize(
    "rule_file",
    [
        pytest.param(None, id="source-missing"),
        pytest.param("## Heading\n\nNo rule here.\n", id="rule-absent"),
        pytest.param(
            f"{RULE_LEAD} one.\n{RULE_LEAD} two.\n", id="rule-not-unique"
        ),
        pytest.param(f"```\n{RULE_LEAD} fenced.\n```\n", id="rule-only-fenced"),
    ],
)
def test_unreadable_rule_source_grants_no_exemption(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    rule_file: str | None,
) -> None:
    _ratified_repo(tmp_path)
    script = _isolated_lint(tmp_path, rule_file)
    artifact, calls, prompts = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU", script=script
    )
    assert calls == "2", "the exemption held without its recorded rule"
    assert "ratification-token trigger" in artifact["reason"]
    assert (prompts / "2.txt").read_text() == (prompts / "1.txt").read_text()


@pytest.mark.parametrize("row", ["EK68", "EK69", "EK84", "EK85"])
def test_charted_ratified_brief_origins_do_not_fire_the_trigger(
    tmp_path: Path, row: str
) -> None:
    repo = _ratified_repo(tmp_path)
    assert LINT.is_bare_ratification_origin(EK_ORIGINS[row], repo, _unit_sot(repo)) is False


def test_elided_must_do_with_a_second_quote_still_fires(tmp_path: Path) -> None:
    # EK66 elides part of its must-do and quotes a second statement, so it is
    # neither one citation nor a span the cited file holds verbatim.
    repo = _ratified_repo(tmp_path)
    assert LINT.is_bare_ratification_origin(EK_ORIGINS["EK66"], repo, _unit_sot(repo)) is True


def test_no_repository_grants_no_exemption() -> None:
    assert LINT.is_bare_ratification_origin(EK68_ORIGIN) is True
    assert LINT.is_bare_ratification_origin(EK68_ORIGIN, None) is True


def test_missing_source_identity_grants_no_exemption(tmp_path: Path) -> None:
    repo = _ratified_repo(tmp_path)
    assert LINT.is_bare_ratification_origin(EK68_ORIGIN, repo) is True
    assert LINT.is_bare_ratification_origin(EK68_ORIGIN, repo, None) is True


def test_ratified_contract_source_requires_classifier_confirmation(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    _ratified_repo(tmp_path)
    # The source itself has a valid stamp and contains the quoted must-do.
    # Removing the redundant status text leaves exactly one status line.
    origin = _citation_origin(path="wave.md").replace(" STATUS RATIFIED", " ratified")
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", _ek68_block(origin), "BAU",
        preamble=RATIFIED_STAMP + "\n",
    )
    assert LINT.brief_stamp_refusal(fixture_paths[0].read_text(), "2026-03-04") is None
    assert calls == "2", "source identity unavailable: self-citation skipped stronger confirmation"
    assert artifact["confirm"]["intent"] == "CONFIRMED"
    assert artifact["verdict"] == "CERTIFIED"
    assert artifact["ratified_brief"]["exempt"] is False


@pytest.mark.parametrize(
    "origin",
    [
        pytest.param('verbatim-Andrew "lgtm" (2026-10-19)', id="lgtm"),
        pytest.param('verbatim-Andrew "sounds good" (2026-10-19)', id="sounds-good"),
        pytest.param(EK68_ORIGIN_NO_PATH, id="no-path"),
        pytest.param(EK68_ORIGIN_NO_DATE, id="no-date"),
        pytest.param(
            f"verbatim-Andrew {RATIFY_QUOTE} "
            "(`roadmaps/sample-garden-plan-2026-03-04.md` STATUS RATIFIED; "
            f"must-do 3: {EK68_MUST_DO})",
            id="date-only-in-file-name",
        ),
        pytest.param(
            f"verbatim-Andrew {RATIFY_QUOTE} (2026-03-04, STATUS RATIFIED; must-do 3: "
            '"Guidance lives in `roadmaps/guidance.md` and is read at every seat start.")',
            id="path-only-inside-quote",
        ),
        pytest.param(
            "ratified 2026-03-04 in `roadmaps/sample-garden-plan.md`",
            id="unquoted-ratified-without-must-do",
        ),
        pytest.param(
            'verbatim-Andrew "lgtm" (2026-03-04, `roadmaps/brief.md`; must-do 2: '
            '"ship it now")',
            id="must-do-quote-too-short",
        ),
        pytest.param(
            f"verbatim-Andrew {RATIFY_QUOTE} (2026-03-04, "
            "`roadmaps/sample-garden-plan-2026-03-04.md` STATUS RATIFIED)",
            id="acceptance-quote-only-with-path-and-date",
        ),
    ],
)
def test_ambiguous_ratification_origins_still_fire_the_trigger(
    tmp_path: Path, origin: str
) -> None:
    # Every cited file exists and holds the must-do, so only the ORIGIN's
    # shape decides.
    repo = _ratified_repo(tmp_path)
    assert LINT.is_bare_ratification_origin(origin, repo, _unit_sot(repo)) is True


@pytest.mark.parametrize("form", ["wanna update", "want to update", "Want to update"])
def test_update_request_token_fires_the_trigger(form: str) -> None:
    assert LINT.is_bare_ratification_origin(f'"{form} the shelf list" (2026-10-19)') is True


def _restamp(path: Path, status: str) -> None:
    """Replace the brief's ratification stamp line with status ("" removes it)."""
    text = path.read_text(encoding="utf-8")
    assert text.count(RATIFIED_STAMP) == 1, text
    path.write_text(text.replace(RATIFIED_STAMP, status), encoding="utf-8")


@pytest.mark.parametrize(
    "stamp",
    [
        pytest.param(RATIFIED_STAMP, id="F1-quoted-payload"),
        pytest.param(
            _stamp(payload="ratified by Andrew at the sitting"), id="unquoted-payload"
        ),
        # Plain STATUS after an unrelated bold span is not a status line.
        pytest.param(
            RATIFIED_STAMP + "See **appendix** — STATUS appears in examples.\n",
            id="B14-status-after-a-bold-span",
        ),
    ],
)
def test_canonical_ratified_status_grants_distinct_source_exemption(
    tmp_path: Path, stamp: str
) -> None:
    repo = _ratified_repo(tmp_path)
    _restamp(repo / MODEL_POOL_BRIEF, stamp)
    assert LINT.ratified_brief_refusal(EK68_ORIGIN, repo, _unit_sot(repo)) is None


@pytest.mark.parametrize("spelling", ["plain-path", "symlink", "hard-link"])
def test_contract_export_cannot_substitute_for_a_certified_brief(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path, spelling: str
) -> None:
    _ratified_repo(tmp_path)
    sot = fixture_paths[0]
    assert sot.parent == tmp_path
    sot.write_text("# Wave\n", encoding="utf-8")
    cited = {
        "plain-path": sot.name,
        "symlink": "roadmaps/wave-link.md",
        "hard-link": "roadmaps/wave-hard-link.md",
    }[spelling]
    if spelling == "symlink":
        (tmp_path / cited).symlink_to(sot)
    elif spelling == "hard-link":
        os.link(sot, tmp_path / cited)
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68",
        _ek68_block(_citation_origin(path=cited)), "BAU",
        preamble=RATIFIED_STAMP + "\n",
    )
    # An exported contract is not a ratified brief: its ORIGIN introduces
    # another status token. No file identity exemption substitutes for that check.
    sot_text = (tmp_path / cited).read_text(encoding="utf-8")
    assert LINT.brief_stamp_refusal(sot_text, "2026-03-04") == _count(2)
    assert EK68_MUST_DO[1:-1] in sot_text
    assert calls == "2", f"a citation of the SoT itself skipped the confirm pass: {cited}"
    assert "ratification-token trigger" in artifact["reason"]
    assert artifact["ratified_brief"]["exempt"] is False


NOT_THE_STAMP = "the status line is not `**STATUS: RATIFIED <YYYY-MM-DD>** — <payload>`"
TEMPLATE = "the stamp payload holds a template placeholder"
# EO71e: refusals of the reading rule in brief_stamp_refusal.
HIDDEN = (
    "the cited brief holds an HTML comment, CDATA section, declaration"
    " or processing instruction"
)
NOT_AFTER_BLANK = (
    "the cited brief's status line does not follow a blank line or the start of the brief"
)
CHANGES = "the cited brief's status line changes when it is normalized"
BREAKS = "the cited brief's line breaks change when it is normalized"
BELOW = "the cited brief's status line sits below the first heading-like line"


@pytest.mark.parametrize(
    ("status", "refusal"),
    [
        pytest.param("**STATUS:** DRAFT 2026-03-04\n", NOT_THE_STAMP, id="draft"),
        pytest.param("", "the cited brief holds 0 status lines, not one", id="no-status-line"),
        pytest.param(f"**STATUS: RATIFIED** — {STAMP_PAYLOAD}\n", NOT_THE_STAMP, id="undated"),
        pytest.param(_stamp(status="ratified"), NOT_THE_STAMP, id="lowercase-ratified"),
        pytest.param(
            "```\n" + RATIFIED_STAMP + "```\n",
            "the cited brief's status line is fenced",
            id="status-only-fenced",
        ),
        pytest.param(
            RATIFIED_STAMP + "\n**Status:** DRAFT\n",
            "the cited brief holds 2 status lines, not one",
            id="second-status-line",
        ),
        pytest.param(
            RATIFIED_STAMP + "#**STATUS: PROPOSED 2026-10-20** — later note\n",
            "the cited brief holds 2 status lines, not one",
            id="F4-decorated-second-status-line",
        ),
        # A status token anywhere makes a status line, so each is counted as the
        # one line and refused as not the column-0 stamp.
        pytest.param("Stamped " + RATIFIED_STAMP, NOT_THE_STAMP, id="status-not-at-line-start"),
        pytest.param("    " + RATIFIED_STAMP, NOT_THE_STAMP, id="status-only-in-indented-code"),
        pytest.param(
            f"**STATUS:** RATIFIED 2026-03-04 — {STAMP_PAYLOAD}\n", NOT_THE_STAMP,
            id="bare-label",
        ),
        pytest.param(
            "**STATUS:** RATIFIED 2026-03-04 — <Andrew's ratifying words>\n",
            NOT_THE_STAMP,
            id="bare-label-template-payload",
        ),
        pytest.param("**STATUS: RATIFIED 2026-03-04**\n", NOT_THE_STAMP, id="no-payload"),
        pytest.param("**STATUS: RATIFIED 2026-03-04** — \n", NOT_THE_STAMP, id="empty-payload"),
        pytest.param(
            _stamp(status="DRAFT"), "the stamp status DRAFT is not RATIFIED",
            id="draft-in-stamp-shape",
        ),
        pytest.param(
            _stamp(status="APPROVED"), "the stamp status APPROVED is not RATIFIED",
            id="status-outside-the-set",
        ),
        pytest.param(
            _stamp(payload="<Andrew's ratifying words>"), TEMPLATE, id="template-angle-slot"
        ),
        pytest.param(_stamp(payload="Andrew: TBD"), TEMPLATE, id="template-tbd"),
        pytest.param(_stamp(payload="Andrew: {{quote}}"), TEMPLATE, id="template-braces"),
        pytest.param(_stamp(payload='Andrew: ""'), TEMPLATE, id="template-empty-quote"),
        # The ellipsis folds under NFKC, so the stamp line changes when it is
        # normalized; the elided-quote rule is pinned on the stamp line itself
        # (test_r8_payload_character_allow_list).
        pytest.param(_stamp(payload='Andrew: "…"'), CHANGES, id="template-elided-quote"),
        pytest.param(
            _stamp(payload='ratified in session: "Ratify the sample plan."'),
            "the stamp payload does not name the configured person",
            id="signer-not-named",
        ),
    ],
)
def test_cited_brief_without_its_ratified_status_gets_no_exemption(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    status: str,
    refusal: str,
) -> None:
    repo = _ratified_repo(tmp_path)
    _restamp(repo / MODEL_POOL_BRIEF, status)
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU"
    )
    assert calls == "2", (
        f"a cited brief without its ratified status skipped the confirm pass: {status!r}"
    )
    assert "ratification-token trigger" in artifact["reason"]
    assert artifact["ratified_brief"] == {
        "exempt": False,
        "refusal": f"{refusal}: {MODEL_POOL_BRIEF}",
    }


# No Markdown is read, and the brief is normalized first. A void stem
# anywhere outside the stamp's fixed prefix, fenced or not, with `_` and `*`
# dropped, refuses by line and stem; exactly one line may hold a status token
# (upper-case `STATUS` then a colon, or `status` then an upper-case word), it
# must sit outside any fence, and only the column-0 stamp certifies; an
# unclosed fence refuses first. Case ids A1-E7 are the EO71 design matrix;
# `prior-` cases are earlier rounds' inputs that still hold. Lines count from
# the brief's `# Brief` heading, so the stamp is line 3.
FENCE = "the cited brief holds an unclosed fence"
FENCED = "the cited brief's status line is fenced"
R4_WITHDRAWAL = '#**STATUS: WITHDRAWN 2026-10-13** — Operator: "I withdraw it"'
# An odd inline-code run before the bold span (the third review's probe).
R3_WITHDRAWAL = "See `**`, then **STATUS: WITHDRAWN**"
VOID_WORDS = {
    "D1": ("withdr", ("WITHDRAWN", "Withdrawn", "withdrew", "withdrawing", "withdrawal")),
    "D2": ("revok", ("REVOKED", "revoke", "revoking")),
    "D3": ("revoc", ("REVOCATION", "revocable")),
    "D4": ("rescind", ("RESCINDED", "rescinds")),
    "D5": ("rescis", ("RESCISSION",)),
    "D6": ("supersed", ("SUPERSEDED", "supersedes", "Superseding")),
    "D7": ("supersess", ("SUPERSESSION",)),
    "D8": ("void", ("VOID", "VOIDED", "voids")),
    "D9": ("retract", ("RETRACTED", "retraction")),
    "D10": ("withdr", ("withdrawn",)),
    "D14": ("cancel", ("CANCELLED", "cancels")),
    "D15": ("annul", ("ANNULLED", "annulment")),
    "D16": ("nullif", ("NULLIFIED", "nullifies")),
}


def _void(stem: str, line: int) -> str:
    return f"line {line} holds the void stem {stem}"


def _count(lines: int) -> str:
    return f"the cited brief holds {lines} status lines, not one"


def _not_ratified(status: str) -> str:
    return f"the stamp status {status} is not RATIFIED"


def _then(line: str) -> str:
    """The clean stamp line, then line."""
    return RATIFIED_STAMP + line + "\n"


def _stamp_refusal(status: str) -> str | None:
    """brief_stamp_refusal on a brief whose stamp line is replaced by status."""
    brief = _brief("Pools are read live.")
    assert brief.count(RATIFIED_STAMP) == 1, brief
    return LINT.brief_stamp_refusal(brief.replace(RATIFIED_STAMP, status), "2026-03-04")


@pytest.mark.parametrize(
    ("status", "refusal"),
    [
        pytest.param(RATIFIED_STAMP, None, id="clean-stamp"),
        # A. The void rule: the line is read as text.
        pytest.param(_then(R4_WITHDRAWAL), _void("withdr", 4), id="A1-r4-withdrawal"),
        pytest.param(
            _then("Note: **_STATUS:_ WITHDRAWN**"), _void("withdr", 4),
            id="A2-emphasis-inside-bold",
        ),
        pytest.param(
            _then("Note: **[STATUS](#status): WITHDRAWN**"), _void("withdr", 4),
            id="A3-bold-link",
        ),
        pytest.param(_then("- [x] STATUS: WITHDRAWN"), _void("withdr", 4), id="A4-checked-task"),
        pytest.param(
            _then(R3_WITHDRAWAL), _void("withdr", 4), id="A5-odd-code-run-before-bold"
        ),
        pytest.param(
            _then(r"See \*\* then **STATUS: WITHDRAWN**"), _void("withdr", 4),
            id="A6-escaped-run-before-bold",
        ),
        pytest.param(_then("    Status: withdrawn"), _void("withdr", 4), id="A7-four-spaces"),
        pytest.param(_then("\tStatus: withdrawn"), _void("withdr", 4), id="A8-tab"),
        pytest.param(
            _then("> Status: revoked 2026-10-13"), _void("revok", 4), id="A9-blockquote"
        ),
        pytest.param(
            _then("## Status: superseded by roadmaps/x.md"), _void("supersed", 4),
            id="A10-heading",
        ),
        pytest.param(
            _then("<!-- **STATUS: WITHDRAWN** -->"), HIDDEN, id="A11-html-comment"
        ),
        pytest.param(
            _then("`**STATUS: WITHDRAWN**` is the shape"), _void("withdr", 4),
            id="A12-inline-code",
        ),
        pytest.param(
            _then("Statuses: all withdrawn"), _void("withdr", 4), id="A13-statuses-substring"
        ),
        pytest.param(
            _then("the Rescission Note: STATUS"), _void("rescis", 4),
            id="A14-stem-before-status",
        ),
        pytest.param(_then("status: WITHDRAWN"), _void("withdr", 4), id="A15-lowercase-lead"),
        pytest.param(_then("STATUS: withdrawn"), _void("withdr", 4), id="A16-lowercase-value"),
        pytest.param(
            _then("Status: WITHDRAWN\nStatus: REVOKED"), _void("withdr", 4),
            id="A17-first-void-line-before-count",
        ),
        pytest.param("Status: WITHDRAWN\n", _void("withdr", 3), id="A18-withdrawal-alone"),
        pytest.param(
            _then('Andrew: "avoid the devoid status, it is unavoidable"'), _void("void", 4),
            id="A19-avoid-devoid-accepted-false-refusal",
        ),
        # A plain prose line below the stamp certifies.
        pytest.param(_then("Andrew took this back on 10-20."), None, id="A20-prose-line"),
        pytest.param(_then("**STATUS:**\nWITHDRAWN"), _void("withdr", 5), id="A21-value-on-next-line"),
        pytest.param(
            _then("- **R2's decider is withdrawn.**"), _void("withdr", 4),
            id="A22-void-word-without-status-refuses",
        ),
        # B. The closed stem list; the stamp payload is scanned like any line.
        pytest.param(_then("**STATUS: WITHDRAWN**"), _void("withdr", 4), id="B1-withdrawn"),
        pytest.param(_then("Status: withdrew"), _void("withdr", 4), id="B1-withdrew"),
        pytest.param(_then("Status: a withdrawal"), _void("withdr", 4), id="B1-withdrawal"),
        pytest.param(_then("Status: revoked"), _void("revok", 4), id="B2-revoked"),
        pytest.param(_then("Status: a revocation"), _void("revoc", 4), id="B3-revocation"),
        pytest.param(_then("Status: rescinded"), _void("rescind", 4), id="B4-rescinded"),
        pytest.param(_then("Status: rescission"), _void("rescis", 4), id="B5-rescission"),
        pytest.param(_then("Status: superseded"), _void("supersed", 4), id="B6-superseded"),
        pytest.param(_then("Status: supersession"), _void("supersess", 4), id="B7-supersession"),
        pytest.param(_then("Status: void"), _void("void", 4), id="B8-void"),
        pytest.param(_then("Status: voided"), _void("void", 4), id="B8-voided"),
        pytest.param(_then("Status: retracted"), _void("retract", 4), id="B9-retracted"),
        pytest.param(_then("Status: cancelled"), _void("cancel", 4), id="B10-cancelled"),
        pytest.param(
            _then("**Status: Cancelled**"), _void("cancel", 4), id="B10-mixed-case-cancelled"
        ),
        pytest.param(_then("Status: annulled"), _void("annul", 4), id="B11-annulled"),
        pytest.param(_then("Status: nullified"), _void("nullif", 4), id="B12-nullified"),
        pytest.param(
            _stamp(payload='Andrew: "Ratify the sample plan." Withdrawn 2026-10-20.'),
            _void("withdr", 3), id="B13-payload-withdrawn",
        ),
        pytest.param(
            _stamp(
                payload='Andrew: "ratify" (superseded by roadmaps/sample-later-plan-2026-03-09.md)'
            ),
            _void("supersed", 3), id="B14-payload-superseded",
        ),
        pytest.param(
            _stamp(payload='cancelled — Andrew: "Yes, ratify it"'), _void("cancel", 3),
            id="B15-payload-cancelled",
        ),
        pytest.param(
            _stamp(payload='Andrew: "Ratify the sample plan" · I stamp STATUS: RATIFIED 2026-03-04'),
            None, id="B16-status-token-in-payload",
        ),
        pytest.param(
            _then("- Status: commit `0808ceb`. Verified … 0 wrongly dropped."), _count(2),
            id="B17-dropped-is-not-a-stem-counted-as-a-status-line",
        ),
        pytest.param(
            _then("**Status: Abandoned**"), _count(2),
            id="B18-mixed-case-unlisted-word-refuses-by-count",
        ),
        # C. The count reads status tokens.
        pytest.param(
            _then("#**STATUS: PROPOSED 2026-10-20** — later note"), _count(2),
            id="C1-decorated-second-stamp",
        ),
        pytest.param(_then("**STATUS:** proposed"), _count(2), id="C2-colon-branch"),
        pytest.param(_then("## Status — DEPLOYED"), _count(2), id="C3-upper-word-branch"),
        pytest.param(_then("> **STATUS: ABANDONED**"), _count(2), id="C4-unlisted-upper-word"),
        pytest.param(_then("- [x] STATUS DEFERRED"), _count(2), id="C5-task-box-no-colon"),
        pytest.param(RATIFIED_STAMP + RATIFIED_STAMP, _count(2), id="C6-stamp-twice"),
        # Any-case `status` then a colon is a token: a title-case or lower-case
        # second status line refuses by the count.
        pytest.param(
            _then("**Status:** Rejected 2026-10-20"), _count(2), id="C22-title-case-rejected-dated"
        ),
        pytest.param(
            _then("**Status:** Reverted by Andrew"), _count(2), id="C22-title-case-reverted"
        ),
        pytest.param(_then("**Status:** Draft"), _count(2), id="C22-title-case-draft"),
        pytest.param(_then("**Status: Expired**"), _count(2), id="C22-colon-inside-bold-expired"),
        pytest.param(_then("**status:** rejected"), _count(2), id="C22-lower-case-rejected"),
        pytest.param(
            _then("The PR status: green"), _count(2),
            id="C23-mid-line-prose-colon-accepted-false-refusal",
        ),
        pytest.param(
            _then("statuses and the status quo hold"), None, id="C24-no-colon-no-upper-word"
        ),
        pytest.param(_then("Status — OK"), None, id="C7-two-letter-word"),
        pytest.param(_then("the status DB column"), None, id="C8-status-then-two-letters"),
        pytest.param(
            _then(
                '- 2026-09-02 — records correction: the session reference "#257" in the '
                "STATUS stamp and the Session line"
            ),
            None, id="C9-upper-status-in-prose",
        ),
        pytest.param(
            _then("- **Option A (Runner-generic lifecycle status):** Map …"), _count(2),
            id="C10-lowercase-status-colon-accepted-false-refusal",
        ),
        pytest.param(
            _then("- Status: `fetch/market_calendar.py` + fetcher changes"), _count(2),
            id="C11-status-colon-code-accepted-false-refusal",
        ),
        pytest.param(_then("- **`status` (partial):**"), None, id="C12-bold-code-status"),
        pytest.param(
            _then("See **appendix** — STATUS appears in examples."), None,
            id="C13-status-after-a-bold-span",
        ),
        pytest.param(_then("Statuses — DEPLOYED"), None, id="C14-statuses-upper-word"),
        pytest.param(_then("STATUSES: DONE"), None, id="C14-upper-statuses-colon"),
        pytest.param(_then("mystatus: DONE"), None, id="C15-status-inside-a-word"),
        pytest.param(
            _then("- Status 2026-08-15: its dependency is now DEPLOYED"), None,
            id="C16-upper-word-later-in-line",
        ),
        pytest.param(
            _then("x.com/theo/status/2095751225283350624"), None, id="C17-status-in-a-url"
        ),
        pytest.param(_then("# Statuses of things"), None, id="C18-statuses-heading"),
        pytest.param(_then("#hashtag status"), None, id="C18-hashtag"),
        pytest.param(_then("Statusquo notes"), None, id="C18-statusquo"),
        pytest.param(
            _then("The status of this brief is final."), None, id="C18-mid-line-prose"
        ),
        pytest.param(_then("# Sharpen brief title"), None, id="C18-title"),
        pytest.param("", _count(0), id="C19-no-status-line"),
        # D. The grammar on the one token line.
        pytest.param(" " + RATIFIED_STAMP, NOT_THE_STAMP, id="D1-one-space"),
        pytest.param("   " + RATIFIED_STAMP, NOT_THE_STAMP, id="D1-three-spaces"),
        pytest.param("    " + RATIFIED_STAMP, NOT_THE_STAMP, id="D1-four-spaces"),
        pytest.param(RATIFIED_STAMP.rstrip() + "   \r\n", None, id="D2-trailing-space-crlf"),
        pytest.param("Stamped " + RATIFIED_STAMP, NOT_THE_STAMP, id="D3-mid-line-stamp"),
        pytest.param(
            "**STATUS:** RATIFIED 2026-03-04 — Andrew\n", NOT_THE_STAMP, id="D4-lookalike"
        ),
        pytest.param(_stamp(status="WITHDRAWN"), _void("withdr", 3), id="D5-void-before-grammar"),
        pytest.param(_stamp(status="PROPOSED"), _not_ratified("PROPOSED"), id="D6-proposed"),
        pytest.param(_stamp(status="ratified"), NOT_THE_STAMP, id="D7-lowercase-ratified"),
        # E. Fenced text is read like any other; an unclosed fence refuses first.
        pytest.param("```\n" + RATIFIED_STAMP + "```\n", FENCED, id="E1-stamp-fenced"),
        pytest.param(
            RATIFIED_STAMP + "```\n**STATUS: WITHDRAWN 2026-10-20** — Andrew\n```\n",
            _void("withdr", 5), id="E2-fenced-withdrawal-refuses",
        ),
        pytest.param(
            RATIFIED_STAMP + "```\n**STATUS: WITHDRAWN 2026-10-20** — Andrew\n", FENCE,
            id="E3-unclosed-fence-withdrawal",
        ),
        pytest.param(RATIFIED_STAMP + "```text\n", FENCE, id="E4-unclosed-fence-at-end"),
        # A stamp right under a closing fence does not follow a blank line.
        pytest.param(
            "~~~\nexample\n~~~\n" + RATIFIED_STAMP, NOT_AFTER_BLANK, id="E5-closed-tilde-fence"
        ),
        pytest.param(
            "````\n```\n````\n" + RATIFIED_STAMP, NOT_AFTER_BLANK, id="E5-longer-fence"
        ),
        pytest.param(
            "```\n**STATUS: WITHDRAWN**\n~~~\n" + RATIFIED_STAMP, FENCE, id="E6-wrong-closer"
        ),
        pytest.param(
            _then("Status: WITHDRAWN") + "```\n", FENCE, id="E7-fence-before-void"
        ),
        # Earlier rounds' inputs that still hold.
        pytest.param(_then("#STATUS: withdrawn"), _void("withdr", 4), id="prior-hash-lead"),
        pytest.param(_then("## Status-quo review"), None, id="prior-status-quo-heading"),
        pytest.param(
            _then("- status: superseded by roadmaps/x.md"), _void("supersed", 4),
            id="prior-bullet-lowercase",
        ),
        pytest.param(
            _then("1. Status — rescinded"), _void("rescind", 4), id="prior-ordered-list"
        ),
        pytest.param(_then("Status: WITHDRAWN"), _void("withdr", 4), id="prior-plain-lead"),
        pytest.param(
            _then("   Status: WITHDRAWN"), _void("withdr", 4), id="prior-three-spaces"
        ),
        pytest.param(_then("* [ ] STATUS: WITHDRAWN"), _void("withdr", 4), id="prior-open-task"),
        pytest.param(
            _then("1. [X] STATUS: WITHDRAWN"), _void("withdr", 4),
            id="prior-ordered-checked-task",
        ),
        pytest.param(
            _then('####### **STATUS: WITHDRAWN 2026-10-13** — Operator: "I withdraw it"'),
            _void("withdr", 4), id="prior-seven-hashes",
        ),
        pytest.param(
            _then("Note: **STATUS: WITHDRAWN 2026-10-13** by Andrew"), _void("withdr", 4),
            id="prior-mid-line",
        ),
        pytest.param(
            _then("    - **Status:** withdrawn"), _void("withdr", 4), id="prior-indented-bold"
        ),
        pytest.param(
            _then("\t**STATUS: WITHDRAWN 2026-10-13** — Andrew"), _void("withdr", 4),
            id="prior-tab-bold",
        ),
        pytest.param(
            _then("__STATUS: WITHDRAWN 2026-10-13__ — Andrew"), _void("withdr", 4),
            id="prior-underscores",
        ),
        pytest.param(
            _then("** STATUS: WITHDRAWN 2026-10-13** — Andrew"), _void("withdr", 4),
            id="prior-space-in-bold",
        ),
        pytest.param(
            _then('**Status: WITHDRAWN 2026-10-13** — Operator: "I withdraw it"'),
            _void("withdr", 4), id="prior-mixed-case",
        ),
        pytest.param(
            _then("Note: __STATUS: WITHDRAWN 2026-10-13__ by Andrew"), _void("withdr", 4),
            id="prior-underscores-mid-line",
        ),
        pytest.param(
            _then("Note: ** STATUS: WITHDRAWN 2026-10-13** by Andrew"), _void("withdr", 4),
            id="prior-space-in-bold-mid-line",
        ),
        pytest.param(
            _then("Note: **Status: WITHDRAWN 2026-10-13** by Andrew"), _void("withdr", 4),
            id="prior-mixed-case-mid-line",
        ),
        pytest.param(
            _then("> ## **STATUS: WITHDRAWN 2026-10-13**"), _void("withdr", 4),
            id="prior-quoted-heading",
        ),
        pytest.param(
            _then("- # **STATUS: WITHDRAWN 2026-10-13**"), _void("withdr", 4),
            id="prior-bullet-heading",
        ),
        pytest.param(
            _then("\u00a0**STATUS: WITHDRAWN 2026-10-13**"), _void("withdr", 4),
            id="prior-nbsp",
        ),
        pytest.param(
            _then("\uff03**STATUS: WITHDRAWN 2026-10-13**"), _void("withdr", 4),
            id="prior-fullwidth-hash",
        ),
        pytest.param(
            _then("See `**STATUS: WITHDRAWN**` for the shape"), _void("withdr", 4),
            id="prior-inline-code",
        ),
        pytest.param(
            f"Note: **_STATUS:_ RATIFIED 2026-03-04** — {STAMP_PAYLOAD}\n", NOT_THE_STAMP,
            id="prior-italic-inside-bold-ratified",
        ),
        pytest.param(
            _then("***STATUS: WITHDRAWN***"), _void("withdr", 4), id="prior-bold-italic"
        ),
        pytest.param(
            _then("Note: ***STATUS: WITHDRAWN***"), _void("withdr", 4),
            id="prior-bold-italic-mid-line",
        ),
        pytest.param(
            _then("See **appendix** — **STATUS: WITHDRAWN**"), _void("withdr", 4),
            id="prior-bold-status-after-a-bold-span",
        ),
        pytest.param(
            _then("Note: my__var then __STATUS: WITHDRAWN 2026-10-13__"), _void("withdr", 4),
            id="prior-intraword-underscores-before",
        ),
        pytest.param(_then("**Status:** DRAFT"), _count(2), id="prior-second-status-line"),
        pytest.param(_then("Status: DRAFT"), _count(2), id="prior-plain-second-line"),
        # A void token in the stamp's own status slot.
        *(
            pytest.param(_stamp(status=word), _void(stem, 3), id=f"prior-{case}-{word}")
            for case, (stem, words) in VOID_WORDS.items()
            for word in words
        ),
        # An unlisted word still refuses, by the stamp's status set.
        *(
            pytest.param(_stamp(status=word), _not_ratified(word), id=f"prior-D11-{word}")
            for word in ("DRAFT", "APPROVED", "ABANDONED")
        ),
        pytest.param(
            RATIFIED_STAMP + _stamp(status="WITHDRAWN", day="2026-10-20"),
            _void("withdr", 4), id="prior-void-before-count",
        ),
        pytest.param(
            _stamp(payload='Andrew, verbatim: "This is a revocation"'), _void("revoc", 3),
            id="prior-revocation-inside-quote",
        ),
        pytest.param(
            _stamp(payload='Andrew: "avoid the devoid path, it is unavoidable"'),
            _void("void", 3), id="prior-avoid-in-payload-accepted-false-refusal",
        ),
    ],
)
def test_status_lines_void_words_and_fences(status: str, refusal: str | None) -> None:
    assert _stamp_refusal(status) == refusal


# EO71 r7: every brief the second-Claude review found certifying now refuses.
# R7_STAMP is a valid stamp for the cited date; R7_WITHDRAWAL is the
# withdrawal a CommonMark reader renders as a paragraph in each fence case.
R7_DATE = "2026-10-13"
R7_STAMP = f"**STATUS: RATIFIED {R7_DATE}** — Andrew"
R7_WITHDRAWAL = "**STATUS: WITHDRAWN 2026-10-20** — Andrew"
R7_JOINED = " said yes in the sitting{}withdrawn by Andrew 2026-10-20\n"


def _r7(*lines: str) -> str:
    """R7_STAMP on line 1, then lines."""
    return "\n".join((R7_STAMP, *lines)) + "\n"


def _non_ascii(character: str, line: int) -> str:
    return f"line {line} holds the non-ASCII letter or mark U+{ord(character):04X} ({character})"


@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        # BUG 1: `_` emphasis around the void word.
        pytest.param(
            R7_STAMP + "; since _withdrawn_ by Andrew 2026-10-20\n", _void("withdr", 1),
            id="BUG1-payload-underscore-italic",
        ),
        pytest.param(
            R7_STAMP + "; since __withdrawn__ by Andrew 2026-10-20\n", _void("withdr", 1),
            id="BUG1-payload-dunder-bold",
        ),
        pytest.param(
            _r7("Status — _withdrawn_ by Andrew 2026-10-20"), _void("withdr", 2),
            id="BUG1-line-underscore-italic",
        ),
        pytest.param(
            _r7("_Status_ — _revoked_ 2026-10-20"), _void("revok", 2),
            id="BUG1-line-underscore-revoked",
        ),
        # BUG 2: lines the lint read as fenced and a reader does not.
        pytest.param(
            _r7("", "\t```", "", R7_WITHDRAWAL, "", "\t```"), _void("withdr", 5),
            id="BUG2a-tab-fence",
        ),
        pytest.param(
            _r7("", "  \t```", "", R7_WITHDRAWAL, "", "  \t```"), _void("withdr", 5),
            id="BUG2a-space-tab-fence",
        ),
        # ````a`` is paragraph text, so the last line opens a fence that
        # never closes; the unclosed fence refuses before the void scan.
        pytest.param(
            _r7("", "```a`", R7_WITHDRAWAL, "```"), FENCE,
            id="BUG2b-backtick-info-nonfence",
        ),
        pytest.param(
            _r7("<!--", "```", "-->", "", R7_WITHDRAWAL, "", "<!--", "```", "-->"),
            HIDDEN, id="BUG2c-html-comment-fence",
        ),
        pytest.param(
            _r7("", "<div>", "```", "</div>", "", R7_WITHDRAWAL, "", "<div>", "```", "</div>"),
            _void("withdr", 7), id="BUG2d-html-div-fence",
        ),
        # BUG 3: a Unicode line break joining a withdrawal to the stamp.
        *(
            pytest.param(
                R7_STAMP + R7_JOINED.format(separator), _void("withdr", 2),
                id=f"BUG3-payload-{name}",
            )
            for name, separator in (
                ("U2028", " "), ("U0085", "\x85"), ("U2029", " "),
                ("VT", "\x0b"), ("FF", "\x0c"), ("x1c", "\x1c"),
            )
        ),
        pytest.param(
            _r7("note\x1c```", R7_WITHDRAWAL, "note\x1c```"), _void("withdr", 4),
            id="BUG3-x1c-fence",
        ),
        pytest.param(
            _r7("note ```", R7_WITHDRAWAL, "note ```"), _void("withdr", 4),
            id="BUG3-U2028-fence",
        ),
        # BUG 4: lookalikes, invisible characters and entities.
        pytest.param(
            _r7("**ЅTATUS: WITHDRAWN 2026-10-20**"), _void("withdr", 2),
            id="BUG4-cyrillic-S-status",
        ),
        pytest.param(
            _r7("**ＳＴＡＴＵＳ: WITHDRAWN**"), _void("withdr", 2),
            id="BUG4-fullwidth-status",
        ),
        *(
            pytest.param(
                _r7(f"**STA{character}TUS: WITHDRAWN 2026-10-20**"), _void("withdr", 2),
                id=f"BUG4-{name}-status",
            )
            for name, character in (
                ("zwsp", "​"), ("zwj", "‍"), ("softhyphen", "­"),
                ("bom", "﻿"), ("combining", "́"),
            )
        ),
        pytest.param(
            _r7("**&#83;TATUS: WITHDRAWN 2026-10-20**"), _void("withdr", 2),
            id="BUG4-entity-status",
        ),
        pytest.param(
            _r7("**ST<!-- -->ATUS: WITHDRAWN**"), HIDDEN,
            id="BUG4-html-comment-split-status",
        ),
        pytest.param(
            _r7("**S**TATUS: WITHDRAWN"), _void("withdr", 2), id="BUG4-bold-split-status"
        ),
        pytest.param(
            R7_STAMP + "; WІTHDRAWN 2026-10-20\n", _non_ascii("І", 1),
            id="BUG4-payload-cyrillic-void",
        ),
        # A Cyrillic lookalike on a second line, with no void stem for the
        # void scan to find: only the non-ASCII refusal catches it.
        pytest.param(
            _r7("**ЅTATUS: ABANDONED 2026-10-20** — Andrew"), _non_ascii("Ѕ", 2),
            id="cyrillic-lookalike-on-second-line",
        ),
        pytest.param(
            R7_STAMP + "; with​drawn 2026-10-20\n", _void("withdr", 1),
            id="BUG4-payload-zwsp-void",
        ),
        pytest.param(
            R7_STAMP + "; w&#105;thdrawn 2026-10-20\n", _void("withdr", 1),
            id="BUG4-payload-entity-void",
        ),
        # BUG 5: status then a three-letter upper-case word is a status line.
        pytest.param(_r7("Status — OFF"), _count(2), id="BUG5-three-letter-upper-word"),
    ],
)
def test_r7_second_claude_certifying_inputs_refuse(brief: str, refusal: str) -> None:
    assert LINT.brief_stamp_refusal(brief, R7_DATE) == refusal


def test_r7_clean_brief_with_a_stamp_and_prose_certifies() -> None:
    brief = _r7("", "## Must-dos", "", "1. Pools are read live, and each pick prints one line.")
    assert LINT.brief_stamp_refusal(brief, R7_DATE) is None


def test_r7_status_then_three_upper_case_letters_is_a_second_status_line() -> None:
    # Pins `[A-Z]{3,}` in STATUS_TOKEN_RE: `{4,}` would stop counting `FOO`.
    assert LINT.brief_stamp_refusal(_r7("Status FOO"), R7_DATE) == _count(2)


@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        pytest.param(
            _r7("We avoid that path."), _void("void", 2),
            id="avoid-in-prose-accepted-false-refusal",
        ),
        pytest.param(
            _r7("Andrew with​drew it."), _void("withdr", 2),
            id="stem-split-by-zero-width-space",
        ),
        pytest.param(
            _r7("Andrew with⁠drew it."), _void("withdr", 2),
            id="stem-split-by-word-joiner",
        ),
        pytest.param(
            _r7("Andrew **with**drew it."), _void("withdr", 2),
            id="stem-split-by-star-emphasis",
        ),
        pytest.param(
            _r7("Andrew _with_drew it."), _void("withdr", 2),
            id="stem-split-by-underscore-emphasis",
        ),
        pytest.param(
            _r7("Andrew with&#100;rew it."), _void("withdr", 2),
            id="stem-split-by-html-entity",
        ),
        pytest.param(
            _r7("Andrew with&amp;#100;rew it."), _void("withdr", 2),
            id="stem-split-by-double-encoded-entity",
        ),
        pytest.param(
            R7_STAMP + " in the sitting withdrawn later\n", _void("withdr", 2),
            id="stem-joined-to-stamp-by-U2028",
        ),
        pytest.param(
            _r7("Andrew ⓦithdrew it."), _void("withdr", 2),
            id="stem-with-circled-letter-folded-by-nfkc",
        ),
        pytest.param(
            _r7("Andrew wi͓thdrew it."), _non_ascii("͓", 2),
            id="stem-split-by-combining-mark",
        ),
    ],
)
def test_r7_void_scan_reads_normalized_text(brief: str, refusal: str) -> None:
    assert LINT.brief_stamp_refusal(brief, R7_DATE) == refusal


# EO71 r8: the stamp is an allow-list. Every input the round-2 second-Claude
# review found certifying now refuses, and the round-3 real-brief false
# refusals certify again. S is R7_STAMP, for the cited date R7_DATE.
def _r8_split(character: str) -> str:
    """S, then a second line whose void stem is split by character."""
    return _r7(f"Andrew with{character}drew it 2026-10-20")


R8_JOINED = "the header block holds the void stem withdr across a line break or markup"
R8_COMMENT = HIDDEN
R8_ELEMENT = "the cited brief's status line sits inside or holds an HTML element"
R8_UNRESOLVED = "the cited brief's HTML comments or elements do not resolve"
R8_NO_ANDREW = "the stamp payload does not name the configured person"
# An "Assumptions challenged and dropped" bullet, as real briefs carry one.
R8_DROPPED = (
    "- Assumptions challenged and dropped: the first draft was superseded, the void"
    " path and the cancel step went, and the withdrawn option stays out."
)


def _r8_payload(character: str) -> str:
    """The refusal for a payload character outside the allow-list."""
    category = unicodedata.category(character)
    return f"the stamp payload holds the character U+{ord(character):04X} ({category})"


@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        # (a) Misspelled stems.
        pytest.param(
            R7_STAMP + "; superceded by roadmaps/v2.md 2026-10-20\n", _void("superced", 1),
            id="a-misspelled-payload-superceded",
        ),
        pytest.param(
            _r7("Status — superceded by roadmaps/v2.md"), _void("superced", 2),
            id="a-misspelled-line-superceded",
        ),
        pytest.param(
            _r7("SUPERCEDED by roadmaps/v2.md 2026-10-20"), _void("superced", 2),
            id="a-misspelled-line-SUPERCEDED",
        ),
        pytest.param(
            R7_STAMP + "; recinded 2026-10-20\n", _void("recind", 1),
            id="a-misspelled-payload-recinded",
        ),
        pytest.param(
            R7_STAMP + "; anulled 2026-10-20\n", _void("anull", 1),
            id="a-misspelled-payload-anulled",
        ),
        # (b) A stamp the reader cannot see.
        pytest.param(
            "<!--\n" + R7_STAMP + "\n-->\n", R8_COMMENT, id="b-html-hidden-comment"
        ),
        pytest.param(
            "<script>\n" + R7_STAMP + "\n</script>\n", R8_ELEMENT, id="b-html-hidden-script"
        ),
        pytest.param("<pre>\n" + R7_STAMP + "\n</pre>\n", R8_ELEMENT, id="b-html-hidden-pre"),
        pytest.param(
            "<details>\n\n" + R7_STAMP + "\n\n</details>\n", R8_ELEMENT,
            id="b-html-hidden-details",
        ),
        pytest.param(
            R7_STAMP + "\n<!-- never closed\n", R8_COMMENT, id="b-html-unclosed-comment"
        ),
        pytest.param(R7_STAMP + "\n</div>\n", R8_UNRESOLVED, id="b-html-stray-closer"),
        # A tag left open mid-line, whose `>` sits on the next line: the
        # block-start rule does not see it, the open-tag tail does.
        pytest.param(
            _r7("", 'Intro <span title="', 'x">'), R8_UNRESOLVED,
            id="b-html-open-tag-tail-mid-line",
        ),
        # (c) Separators, controls, unassigned code points and markup.
        *(
            pytest.param(_r8_split(character), R8_JOINED, id=f"c-separator-{name}")
            for name, character in (
                ("U2028", "\u2028"), ("U0085", "\x85"), ("VT", "\x0b"),
                ("x1c", "\x1c"), ("x1d", "\x1d"),
            )
        ),
        *(
            pytest.param(
                _r8_split(character),
                f"line 2 holds the control character U+{ord(character):04X}",
                id=f"c-control-{name}",
            )
            for name, character in (
                ("x01", "\x01"), ("x1f", "\x1f"), ("x7f", "\x7f"), ("x9f", "\x9f"),
            )
        ),
        *(
            pytest.param(
                _r8_split(character),
                f"line 2 holds the unassigned code point U+{ord(character):04X}",
                id=f"c-unassigned-{name}",
            )
            for name, character in (
                ("U2065", "\u2065"), ("UE0080", "\U000e0080"), ("UFFF0", "\ufff0"),
            )
        ),
        pytest.param(_r8_split("<wbr>"), _void("withdr", 2), id="c-markup-wbr"),
        pytest.param(_r8_split("<!-- -->"), R8_COMMENT, id="c-markup-comment"),
        pytest.param(
            _r7("Andrew <em>with</em>drawn it 2026-10-20"), _void("withdr", 2),
            id="c-markup-em-tag",
        ),
        pytest.param(_r7("[WITH](#)DRAWN 2026-10-20"), _void("withdr", 2), id="c-markup-link"),
        pytest.param(
            _r7("`WITH`DRAWN 2026-10-20"), _void("withdr", 2), id="c-markup-backtick"
        ),
        # (d) Emphasis or a comment splitting `status` on a second line.
        pytest.param(
            _r7("**S**TATUS: ABANDONED 2026-10-20"), _count(2), id="d-status-split-bold"
        ),
        pytest.param(_r7("St*at*us: Abandoned"), _count(2), id="d-status-split-italic"),
        pytest.param(
            _r7("**ST<!-- -->ATUS: ABANDONED 2026-10-20**"), R8_COMMENT,
            id="d-status-split-comment",
        ),
        # (e) M2b: a format character outside BRIEF_INVISIBLE splits the stem.
        *(
            pytest.param(
                _r7(f"Andrew with{character}drew it."), _void("withdr", 2),
                id=f"e-format-character-{name}",
            )
            for name, character in (
                ("U00AD", "\u00ad"), ("U2062", "\u2062"), ("U180E", "\u180e"),
                ("UE0041", "\U000e0041"),
            )
        ),
        # (f) M8c: a Latin-1 letter inside a stem.
        pytest.param(
            R7_STAMP + "; w\u00edthdrawn 2026-10-20\n", _non_ascii("\u00ed", 1),
            id="f-latin1-letter-in-stem",
        ),
        # (i) A payload outside the allow-list.
        pytest.param(
            f"**STATUS: RATIFIED {R7_DATE}** — ratified at the sitting\n",
            R8_NO_ANDREW, id="i-payload-names-no-andrew",
        ),
        pytest.param(
            R7_STAMP + ", r\u0430tified\n", _non_ascii("\u0430", 1),
            id="i-payload-cyrillic-lookalike",
        ),
        pytest.param(
            R7_STAMP + "\u200b\n", CHANGES, id="i-payload-raw-zero-width-space"
        ),
        pytest.param(
            "# Brief\n\n## Status\n\n" + R7_STAMP + "\u2028in session\n",
            "line 5 holds the line or paragraph separator U+2028",
            id="i-payload-raw-U2028-below-the-header",
        ),
        # A character NFKC folds (an ellipsis, a no-break space) changes the
        # stamp line when it is normalized, so it refuses (owner ruling
        # 2026-10-24); both inputs certified at r8.
        pytest.param(
            f"**STATUS: RATIFIED {R7_DATE}** — re-dated for amendments A3 and A4"
            " (\u00a7 Amendments); \u2026 Andrew, structured-election: elected\n",
            CHANGES, id="i-payload-ellipsis-changes-when-normalized",
        ),
        pytest.param(
            R7_STAMP + ",\u00a0in session\n", CHANGES,
            id="i-payload-nbsp-changes-when-normalized",
        ),
    ],
)
def test_r8_allow_list_refuses(brief: str, refusal: str) -> None:
    assert LINT.brief_stamp_refusal(brief, R7_DATE) == refusal


@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        # (g) A valid stamp and ordinary prose.
        pytest.param(
            _r7("", "Ordinary header prose about pools.", "", "## Must-dos", "",
                "1. Pools are read live, and each pick prints one line."),
            None, id="g-clean-brief",
        ),
        # (h) Void words in body prose below the first `## ` certify; the
        # same bullet in the header block refuses.
        pytest.param(
            _r7("", "## Assumptions challenged and dropped", "", R8_DROPPED), None,
            id="h-void-words-in-the-body-certify",
        ),
        pytest.param(
            _r7(R8_DROPPED, "", "## Assumptions"), _void("supersed", 2),
            id="h-void-words-in-the-header-refuse",
        ),
    ],
)
def test_r8_void_scan_reads_the_stamp_and_header_only(brief: str, refusal: str | None) -> None:
    assert LINT.brief_stamp_refusal(brief, R7_DATE) == refusal


# The payload is allow-listed by character class: non-ASCII punctuation,
# symbols and spaces that NFKC leaves alone pass, as the live stamps carry
# them, and Andrew may be named after a leading clause.
@pytest.mark.parametrize(
    "brief",
    [
        pytest.param(
            R7_STAMP + ', verbatim: "yes" \u00b7 elected \u2014 see \u00a7 Amendments\n',
            id="i-payload-punctuation-certifies",
        ),
        pytest.param(
            f"**STATUS: RATIFIED {R7_DATE}** — re-dated for amendments A3 and A4"
            " (\u00a7 Amendments); ... Andrew, structured-election: elected\n",
            id="i-payload-andrew-after-a-leading-clause-certifies",
        ),
    ],
)
def test_r8_payload_allows_punctuation_symbols_and_spaces(brief: str) -> None:
    assert LINT.brief_stamp_refusal(brief, R7_DATE) is None


# The payload check itself, read on the raw stamp line, so a refusal the brief
# path makes earlier on normalized text is pinned where the payload is read.
@pytest.mark.parametrize(
    ("line", "refusal"),
    [
        pytest.param(R7_STAMP + "\tin session", None, id="i-payload-tab-certifies"),
        pytest.param(
            R7_STAMP + ", r\u0430tified",
            "the stamp payload holds the non-ASCII letter or mark U+0430",
            id="i-payload-cyrillic-letter",
        ),
        pytest.param(
            R7_STAMP + "\u0301", "the stamp payload holds the non-ASCII letter or mark U+0301",
            id="i-payload-combining-mark",
        ),
        pytest.param(R7_STAMP + "\x01", _r8_payload("\x01"), id="i-payload-control"),
        pytest.param(R7_STAMP + "\u00ad", _r8_payload("\u00ad"), id="i-payload-format"),
        pytest.param(R7_STAMP + "\u2065", _r8_payload("\u2065"), id="i-payload-unassigned"),
        pytest.param(R7_STAMP + " \u00b2", _r8_payload("\u00b2"), id="i-payload-non-ascii-digit"),
        pytest.param(
            R7_STAMP + "; w*ith*drawn", "the stamp payload holds the void stem withdr",
            id="i-payload-void-stem",
        ),
        pytest.param(
            R7_STAMP + "; super`ced`ed", "the stamp payload holds the void stem superced",
            id="i-payload-misspelled-void-stem-split-by-backticks",
        ),
        pytest.param(
            R7_STAMP + ': "\u2026"', TEMPLATE, id="i-payload-elided-quote"
        ),
        pytest.param(
            f"**STATUS: RATIFIED {R7_DATE}** — [](Andrew)", R8_NO_ANDREW,
            id="i-payload-signer-only-in-a-link-target",
        ),
    ],
)
def test_r8_payload_character_allow_list(line: str, refusal: str | None) -> None:
    assert LINT.ratification_stamp_refusal(line, R7_DATE) == refusal


# EO71e: the reading rule. Structure (line breaks, fences, HTML openers,
# blocks and tags, the first `## ` heading, the blank line before the stamp)
# is read on the raw brief, as a renderer reads it; words (status tokens,
# void stems) are read on each line normalized, with markup removed and with
# the header block joined, as a reader sees them; the one stamp line must
# read the same raw and normalized, sit in the header block and follow a
# blank line. Each case is a row of the design's test matrix (sections A-H,
# ids as there), with the message measured on the design prototype. E71_S is
# a valid stamp for E71_DATE; _e71 puts lines under `# Title` and a blank
# line, above a `## Body` section.
E71_DATE = "2026-10-13"
E71_S = f"**STATUS: RATIFIED {E71_DATE}** — Andrew"
E71_H = "# Title\n\n"
E71_B = "\n\n## Body\n\nprose\n"
E71_ZWSP = chr(0x200B)
E71_SHY = chr(0xAD)
E71_NBSP = chr(0xA0)
E71_ELLIPSIS = chr(0x2026)
E71_LSEP = chr(0x2028)
E71_PSEP = chr(0x2029)
E71_SMALL_GT = chr(0xFE65)
E71_FW_A = chr(0xFF21)
E71_FW_LT = chr(0xFF1C)
E71_FW_GT = chr(0xFF1E)
E71_FW_STATUS = "".join(chr(0xFF21 + ord(c) - ord("A")) for c in "STATUS")


def _e71(*lines: str) -> str:
    """E71_H, the lines, then E71_B."""
    return E71_H + "\n".join(lines) + E71_B


@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        pytest.param(_e71(E71_S + " &lt; fill in &gt;"), CHANGES, id="A1-entity-angle-placeholder"),
        pytest.param(_e71(E71_S + " &#123;&#123;signer&#125;&#125;"), CHANGES, id="A2-entity-brace-placeholder"),
        pytest.param(_e71(E71_S + ", T&#66;D"), CHANGES, id="A3-entity-TBD"),
        pytest.param(_e71(E71_S + ", in session: &quot;&quot;"), CHANGES, id="A4-entity-empty-quote"),
        pytest.param(_e71(E71_S + ", in ses" + E71_SHY + "sion"), CHANGES, id="A5-soft-hyphen-in-payload"),
        pytest.param(E71_H + f"**STATUS: RATIFIED {E71_DATE}** — " + E71_FW_A + "ndrew" + E71_B, CHANGES, id="A6-fullwidth-A-in-Andrew"),
        pytest.param(_e71(f"&#42;&#42;STATUS: RATIFIED {E71_DATE}&#42;&#42; — Andrew"), CHANGES, id="A7-entity-asterisks"),
        pytest.param(_e71(f"**STATUS: RATIFIED {E71_DATE}** &mdash; Andrew"), CHANGES, id="A8-entity-em-dash"),
        pytest.param(_e71(E71_S + ",&nbsp;in session"), CHANGES, id="A9-entity-nbsp"),
        pytest.param(_e71(E71_S + " " + E71_FW_LT + "fill in" + E71_FW_GT), CHANGES, id="A10-fullwidth-angle-placeholder"),
        pytest.param(_e71(E71_S + ', verbatim: "yes" · elected — see § Amendments – Andrew’s'), None, id="A11-live-punctuation-certifies"),
        pytest.param(_e71(E71_S + "," + E71_NBSP + "in session"), CHANGES, id="A12-literal-nbsp-in-payload"),
        pytest.param(_e71(E71_S + ", elected " + E71_ELLIPSIS + " as written"), CHANGES, id="A13-literal-ellipsis-in-payload"),
        pytest.param(_e71(E71_S + ", in" + E71_ZWSP + "session"), CHANGES, id="A14-zero-width-space-in-payload"),
        pytest.param(E71_H + "intro&#10;more\n\n" + E71_S + E71_B, BREAKS, id="B1-entity-break-above-stamp"),
        pytest.param(_e71(E71_S + " With&#10;drawn"), BREAKS, id="B2-entity-break-inside-stamp"),
        pytest.param(_e71(E71_S + E71_LSEP + "withdrawn"), _void("withdr", 4), id="B3-U2028-in-stamp"),
        pytest.param(_e71(E71_S) + "para" + E71_PSEP + "graph\n", "line 8 holds the line or paragraph separator U+2029", id="B4-U2029-in-body"),
        pytest.param(_e71(E71_S) + "with\x85drawn\n", "line 8 holds the control character U+0085", id="B5-NEL-in-body"),
        pytest.param(_e71(E71_S) + "with\x0cdrawn\n", "line 8 holds the control character U+000C", id="B6-form-feed-in-body"),
        pytest.param(_e71(E71_S).replace("\n", "\r\n"), None, id="B7-crlf-certifies"),
        pytest.param(_e71(E71_S + "\rwithdrawn"), _void("withdr", 4), id="B8-lone-cr-withdrawal"),
        pytest.param(_e71(E71_S) + "para" + E71_LSEP + "graph\n", "line 8 holds the line or paragraph separator U+2028", id="B9-U2028-in-body"),
        pytest.param(E71_H + "intro&#13;more\n\n" + E71_S + E71_B, BREAKS, id="B10-entity-cr-above-stamp"),
        pytest.param(E71_H + "intro&#10;more\n\n" + E71_S + "\r" + E71_ZWSP + "\n" + E71_B, BREAKS, id="B11-break-lost-and-gained-misaligned"),
        pytest.param(E71_H + E71_ZWSP + "\n" + E71_S + E71_B, NOT_AFTER_BLANK, id="B12-cf-only-line-before-stamp"),
        pytest.param(E71_H + "<!--\n\n" + E71_S + "\n\n-->" + E71_B, HIDDEN, id="C1-stamp-in-comment"),
        pytest.param(E71_H + "<!-- old A --&gt; B\n\n" + E71_S + "\n\n-->" + E71_B, HIDDEN, id="C2-entity-closed-comment"),
        pytest.param(E71_H + "<!-- old -" + E71_ZWSP + "->\n\n" + E71_S + "\n\n-->" + E71_B, HIDDEN, id="C3-cf-closed-comment"),
        pytest.param(E71_H + "<!-- old --" + E71_SMALL_GT + "\n\n" + E71_S + "\n\n-->" + E71_B, HIDDEN, id="C4-nfkc-closed-comment"),
        pytest.param(E71_H + "<details>\n&lt;/details&gt;\n\n" + E71_S + E71_B, R8_ELEMENT, id="C5-entity-closed-details"),
        pytest.param(E71_H + "<![CDATA[\n\n" + E71_S + "\n\n]]>" + E71_B, HIDDEN, id="C6-stamp-in-cdata"),
        pytest.param(E71_H + "<?x\n\n" + E71_S + "\n\n?>" + E71_B, HIDDEN, id="C7-stamp-in-processing-instruction"),
        pytest.param(E71_H + "<!DOCTYPE x\n\n" + E71_S + "\n\n>" + E71_B, HIDDEN, id="C8-stamp-in-declaration"),
        pytest.param(E71_H + "<div title=\"\n\n" + E71_S + "\n\n\">" + E71_B, R8_UNRESOLVED, id="C9-stamp-in-div-attribute"),
        pytest.param(E71_H + "<img alt=\"\n\n" + E71_S + "\n\n\">" + E71_B, R8_UNRESOLVED, id="C10-stamp-in-img-alt"),
        pytest.param(E71_H + "<div hidden>\n\n" + E71_S + "\n\n</div>" + E71_B, R8_ELEMENT, id="C11-stamp-in-hidden-div"),
        pytest.param(_e71(E71_S + " <b>x</b>"), R8_ELEMENT, id="C12-stamp-holds-tag"),
        pytest.param(_e71(E71_S) + "</div>\n", R8_UNRESOLVED, id="C13-stray-closing-tag"),
        pytest.param(_e71(E71_S, "", "<br>"), None, id="C14-void-element-after"),
        pytest.param(E71_H + "&lt;!--\n\n" + E71_S + "\n\n--&gt;" + E71_B, None, id="C15-entity-comment-is-text"),
        pytest.param(_e71(E71_S) + "<!-- note -->\n", HIDDEN, id="C16-comment-in-body-only"),
        pytest.param(E71_H + "<pre>\n\n" + E71_S + "\n\n</pre>" + E71_B, R8_ELEMENT, id="C17-stamp-in-pre"),
        pytest.param(E71_H + "<details>\n\n" + E71_S + "\n\n</details>" + E71_B, R8_ELEMENT, id="C18-stamp-in-details"),
        pytest.param(_e71(E71_S, "", "```html", "<!-- sample -->", "```"), None, id="C19-comment-opener-in-fence-is-code"),
        pytest.param(_e71(E71_S, "", "```html", "<div>", "```"), None, id="C20-tag-in-fence-is-code"),
        pytest.param(E71_H + "```\n<div>\n```\n\n" + E71_S + E71_B, None, id="C21-stamp-after-fenced-open-tag"),
        pytest.param(E71_H + "<details \"x\">\n\n" + E71_S + E71_B, R8_UNRESOLVED, id="C22-details-unparsable-tag-block"),
        pytest.param(E71_H + "<div =x hidden>\n\n" + E71_S + E71_B, R8_UNRESOLVED, id="C23-div-unparsable-attr-hidden"),
        pytest.param(E71_H + "<div hidden x=a\"b>\n\n" + E71_S + E71_B, R8_UNRESOLVED, id="C24-div-unquoted-weird-attr"),
        pytest.param(E71_H + "<details/x>\n\n" + E71_S + E71_B, None, id="C25-details-slash-x-is-text"),
        pytest.param(E71_H + "<details \"x\">\n\n" + E71_S + "\n\n</details>" + E71_B, R8_UNRESOLVED, id="C26-details-unparsable-closed-later"),
        pytest.param(E71_H + "<span></span>\n" + E71_NBSP + "\n" + E71_S + E71_B, R8_ELEMENT, id="C27-span-block-then-nbsp-line"),
        pytest.param(E71_H + "<PRE>\n\n" + E71_S + "\n\n</PRE>" + E71_B, R8_ELEMENT, id="C28-pre-uppercase"),
        pytest.param(E71_H + "<textarea x=\"a>b\">\n\n" + E71_S + "\n\n</textarea>" + E71_B, R8_ELEMENT, id="C29-textarea-attr-with-gt"),
        pytest.param(E71_H + "<div\thidden>\n\n" + E71_S + E71_B, R8_ELEMENT, id="C30-div-tab-attr-hidden"),
        pytest.param(E71_H + "```\n" + E71_S + "\n```" + E71_B, FENCED, id="D1-fenced-stamp"),
        pytest.param(E71_H + "```\n" + E71_S + E71_B, FENCE, id="D2-unclosed-fence"),
        pytest.param(E71_H + "&#96;&#96;&#96;\n\n" + E71_S + E71_B, None, id="D3-entity-fence-is-text"),
        pytest.param(E71_H + "```\n&#96;&#96;&#96;\n\n" + E71_S + E71_B, FENCE, id="D4-fence-closed-only-by-entity"),
        pytest.param(E71_H + "~~~\n" + E71_S + "\n~~~" + E71_B, FENCED, id="D5-tilde-fenced-stamp"),
        pytest.param(E71_H + "   ```\n" + E71_S + "\n   ```" + E71_B, FENCED, id="D6-indented-fence-3-spaces"),
        pytest.param("# Title\n\n## Status\n\n" + E71_S + "\n\nprose\n", BELOW, id="E1-stamp-below-first-h2"),
        pytest.param("# Title\n\n## Status\n\n" + E71_S + "\nWithdrawn by Andrew 2026-10-22.\n", BELOW, id="E2-r4-residual-status-section"),
        pytest.param(E71_H + "[//]: # (\n" + E71_S + "\n)" + E71_B, NOT_AFTER_BLANK, id="E3-link-reference-title-hides-stamp"),
        pytest.param(E71_H + "> note\n" + E71_S + E71_B, NOT_AFTER_BLANK, id="E4-blockquote-lazy-continuation"),
        pytest.param("# Title\n" + E71_S + E71_B, NOT_AFTER_BLANK, id="E5-h1-directly-above"),
        pytest.param(_e71(E71_S, "**Session:** 2026-10-13 · 8 questions"), None, id="E6-session-line-after-certifies"),
        pytest.param(E71_S + E71_B, None, id="E7-stamp-first-line-certifies"),
        pytest.param(E71_H + E71_S + "\n\nprose\n", None, id="E8-no-h2-at-all-certifies"),
        pytest.param(E71_H + "| a |\n|---|\n" + E71_S + E71_B, NOT_AFTER_BLANK, id="E9-table-row-continuation"),
        pytest.param(E71_H + E71_S + "\n\n&#35;&#35; Body\n\nwithdrawn\n", _void("withdr", 7), id="E10-entity-h2-is-text"),
        pytest.param(E71_H + E71_S + "\n\n```\n## x\n```\n\nwithdrawn\n", _void("withdr", 9), id="E11-fenced-h2-shortens-header"),
        pytest.param(E71_H + "[//]: # (\n\n" + E71_S + "\n\n)" + E71_B, None, id="E12-link-reference-with-blank-is-text"),
        pytest.param(E71_H + "~~~\nexample\n~~~\n" + E71_S + E71_B, NOT_AFTER_BLANK, id="E13-closing-fence-directly-above"),
        pytest.param(E71_H + "[//]: # (\n" + E71_NBSP + "\n" + E71_S + "\n)" + E71_B, NOT_AFTER_BLANK, id="E14-nbsp-only-line-in-link-title"),
        pytest.param(E71_H + "~~start\n" + E71_NBSP + "\n" + E71_S + "~~" + E71_B, NOT_AFTER_BLANK, id="E15-strike-across-nbsp-line"),
        pytest.param(E71_H + E71_S + "\n\n<div></div>\n## x\n\nWithdrawn 2026-10-20.\n\n## Body\n\nprose\n", _void("withdr", 8), id="E16-html-block-makes-h2-literal"),
        pytest.param(E71_H + E71_S + "\n\n<pre>\n\n## x\n\nWithdrawn 2026-10-20.\n</pre>\n\n## Body\n\nprose\n", _void("withdr", 9), id="E17-pre-block-across-blank-makes-h2-literal"),
        # Only a column-zero `## ` ends the void scan (round 1's rule, restored
        # in round 4), so a void word below a `##` behind one space or below a
        # setext heading refuses: an accepted fail-closed over-refusal.
        pytest.param(E71_H + E71_S + "\n\n ## x\n\nWithdrawn 2026-10-20.\n\n## Body\n\nprose\n", _void("withdr", 7), id="E18-one-space-indented-h2-over-refusal-accepted"),
        pytest.param(E71_H + E71_S + "\n\nNotes\n---\n\nWithdrawn.\n\n## Body\n\nprose\n", _void("withdr", 8), id="E19-setext-h2-over-refusal-accepted"),
        pytest.param(_e71(E71_S, "", "[a]: /u \"", E71_S, "\""), _count(2), id="E20-second-stamp-in-link-title"),
        pytest.param(_e71(E71_S) + "**S**TATUS: ABANDONED 2026-10-20\n", _count(2), id="F1-bold-split-status-body"),
        pytest.param(_e71(E71_S) + "[ST](#)ATUS: ABANDONED 2026-10-20\n", _count(2), id="F2-link-split-status-body"),
        pytest.param(_e71(E71_S) + "ST<b></b>ATUS: ABANDONED 2026-10-20\n", _count(2), id="F3-tag-split-status-body"),
        pytest.param(_e71(E71_S) + "ST&#65;TUS: ABANDONED 2026-10-20\n", _count(2), id="F4-entity-split-status-body"),
        pytest.param(_e71(E71_S) + "a*STATUS: ABANDONED 2026-10-20\n", _count(2), id="F5-star-before-status-body"),
        pytest.param(_e71(E71_S) + "`Sta`tus: ABANDONED 2026-10-20\n", _count(2), id="F6-backtick-split-status-body"),
        pytest.param(_e71(E71_S) + E71_FW_STATUS + ": ABANDONED 2026-10-20\n", _count(2), id="F7-fullwidth-status-body"),
        pytest.param(_e71(E71_S) + "STATUS ON HOLD\n", None, id="F8-status-on-hold"),
        pytest.param(_e71(E71_S) + "Status: OK\n", _count(2), id="F9-status-ok-is-a-token"),
        pytest.param(_e71(E71_S, "", "**STATUS: WITHDRAWN 2026-10-20** — Andrew"), _void("withdr", 5), id="F10-second-stamp-line"),
        pytest.param(_e71(E71_S, "", "Withdrawn 2026-10-20."), _void("withdr", 5), id="G1-plain-withdrawn-header"),
        pytest.param(_e71(E71_S, "", "with**drawn** 2026-10-20."), _void("withdr", 5), id="G2-bold-split-stem"),
        pytest.param(_e71(E71_S, "", "with" + E71_ZWSP + "drawn 2026-10-20."), _void("withdr", 5), id="G3-cf-split-stem"),
        pytest.param(_e71(E71_S, "", "with&#100;rawn 2026-10-20."), _void("withdr", 5), id="G4-entity-split-stem"),
        pytest.param(_e71(E71_S, "", "with", "drawn 2026-10-20."), R8_JOINED, id="G5-line-break-split-stem"),
        pytest.param(_e71(E71_S, "", "with<wbr>drawn 2026-10-20."), _void("withdr", 5), id="G6-wbr-split-stem"),
        pytest.param(_e71(E71_S, "", "[with](#)drawn 2026-10-20."), _void("withdr", 5), id="G7-link-split-stem"),
        pytest.param(_e71(E71_S) + "Withdrawn per Andrew.\n", None, id="G8-body-void-word"),
        pytest.param(_e71(E71_S, "", "We avoid that path."), _void("void", 5), id="G9-avoid-accepted-false-refusal"),
        pytest.param(_e71(E71_S + ', "Ratify the sample plan." Withdrawn 2026-10-20.'), _void("withdr", 3), id="G10-payload-withdrawn"),
        pytest.param(_e71(E71_S, "", "superceded by v2"), _void("superced", 5), id="G11-superceded-misspelling"),
        pytest.param(_e71(E71_S, "", "[x](withdrawn)"), _void("withdr", 5), id="G12-link-target-stem"),
        pytest.param(_e71(E71_S, "", "```", "withdrawn", "```"), _void("withdr", 6), id="G13-fenced-void-word-in-header"),
        pytest.param(_e71(E71_S) + "**STATUS: WITH**DRAWN** 2026-10-20\n", _void("withdr", 8), id="G14-body-token-line-split-stem"),
        pytest.param(_e71(f"**STATUS:** DRAFT {E71_DATE}"), NOT_THE_STAMP, id="H1-draft"),
        pytest.param(_e71(f"**STATUS: WITHDRAWN {E71_DATE}** — Andrew"), _void("withdr", 3), id="H2-withdrawn-status"),
        pytest.param(_e71(f"**STATUS: ratified {E71_DATE}** — Andrew"), NOT_THE_STAMP, id="H3-lowercase-ratified"),
        pytest.param(_e71("**STATUS: RATIFIED 2026-10-12** — Andrew"), "the stamp date 2026-10-12 is not the cited date 2026-10-13", id="H4-wrong-date"),
        pytest.param(_e71("**STATUS: RATIFIED 2099-01-01** — Andrew"), "the stamp date 2099-01-01 is later than today", id="H5-future-date"),
        pytest.param(_e71(f"**STATUS: RATIFIED {E71_DATE}** — the owner"), R8_NO_ANDREW, id="H6-no-andrew"),
        pytest.param(_e71(E71_S + " <name>"), R8_ELEMENT, id="H7-angle-placeholder"),
        pytest.param(_e71(E71_S + " {{signer}}"), TEMPLATE, id="H8-brace-placeholder"),
        pytest.param(_e71(E71_S + ", TBD"), TEMPLATE, id="H9-TBD"),
        pytest.param(_e71(E71_S + ', in session: ""'), TEMPLATE, id="H10-empty-quote"),
        pytest.param(_e71(E71_S + ", rаtified"), _non_ascii(chr(0x0430), 3), id="H11-cyrillic-in-payload"),
        pytest.param(_e71(" " + E71_S), NOT_THE_STAMP, id="H12-one-space-indent"),
        pytest.param(_e71("    " + E71_S), NOT_THE_STAMP, id="H13-four-space-indent"),
        pytest.param(_e71(E71_S, "", E71_S), _count(2), id="H14-two-stamps"),
        pytest.param(_e71(E71_S), None, id="H15-clean-stamp-certifies"),
        pytest.param(_e71(E71_S + "\tin session"), None, id="H16-tab-in-payload-certifies"),
        pytest.param(_e71(E71_S + " ²"), CHANGES, id="H17-non-ascii-digit-in-payload"),
        pytest.param(_e71(f"**STATUS: ABANDONED {E71_DATE}** — Andrew"), _not_ratified("ABANDONED"), id="H18-abandoned-status"),
        pytest.param(_e71(f"**STATUS: RATIFIED {E71_DATE}** — [](Andrew)"), R8_NO_ANDREW, id="H19-signer-only-in-empty-link-target"),
        pytest.param(_e71(f"**STATUS: RATIFIED {E71_DATE}** — see [the brief](#Andrew)"), R8_NO_ANDREW, id="H20-signer-only-in-link-fragment"),
        pytest.param(_e71(f"**STATUS: RATIFIED {E71_DATE}** — [Andrew](#a) said yes"), None, id="H21-signer-in-link-text-certifies"),
    ],
)
def test_eo71e_reading_rule_matrix(brief: str, refusal: str | None) -> None:
    assert LINT.brief_stamp_refusal(brief, E71_DATE) == refusal


# Round 2: structure is read as a CommonMark/GFM renderer reads it. Each row
# certified before this round; the renderer hides the stamp, folds it into a
# collapsed element, puts it inside code or below a level-2 heading, or shows
# an unfilled placeholder.
@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        # Fences: at most three spaces (a tab is not a space), no backtick in a
        # backtick fence's info string, a closer followed only by spaces/tabs.
        pytest.param(E71_H + "\t```\n<!--\n\t```\n\n" + E71_S + "\n\n-->" + E71_B, HIDDEN, id="R2-tab-indented-fence-is-code-block-comment"),
        pytest.param(E71_H + "```x`\n<!--\n```\n\n" + E71_S + "\n\n-->" + E71_B, FENCE, id="R2-backtick-info-is-text-comment"),
        pytest.param(E71_H + "``` a`b\n<!--\n```\n\n" + E71_S + "\n\n-->" + E71_B, FENCE, id="R2-P1-backtick-info-space-comment"),
        pytest.param(E71_H + "``` a`b\n<details>\n```\n\n" + E71_S + E71_B, FENCE, id="R2-P2-backtick-info-details"),
        pytest.param(E71_H + "```\nx\n```" + E71_NBSP + "\n\n" + E71_S + E71_B, FENCE, id="R2-nbsp-after-closer-keeps-fence-open"),
        pytest.param(E71_H + "```\nx\n\t```\n\n" + E71_S + E71_B, FENCE, id="R2-tab-indented-closer-keeps-fence-open"),
        # A fence the lint cannot place (indented, so a list item may hold it,
        # or inside an HTML block) is not skipped, and a stamp below it refuses.
        pytest.param(E71_H + "- a\n\n  ```\n<details>\n```\n\n" + E71_S + E71_B, FENCED, id="R2-P4-list-item-fence-then-details"),
        pytest.param(E71_H + "- a\n\n  ```\nfoo\n```\n\n" + E71_S + E71_B, FENCED, id="R2-list-item-fence-reopens-at-column-zero"),
        pytest.param(E71_H + "<div></div>\n```\n<!--\n```\n\n" + E71_S + E71_B, HIDDEN, id="R2-P12-fence-inside-html-block-comment"),
        pytest.param(E71_H + "<div></div>\n```\n<details/open>\n```\n\n" + E71_S + E71_B, R8_UNRESOLVED, id="R2-fence-inside-html-block-is-read"),
        pytest.param(E71_H + "<pre>\nx </pre >\n```\n<!--\n```\n\n" + E71_S + E71_B, HIDDEN, id="R2-pre-block-open-past-spaced-closer"),
        pytest.param(_e71(E71_S, "", "<pre>x</pre>", "```", "<!-- sample -->", "```"), None, id="R2-fence-after-closed-pre-line-is-code"),
        # HTML blocks: a tag start inside a block that does not parse refuses.
        pytest.param(E71_H + "<div></div><details/open>\n\n" + E71_S + E71_B, R8_UNRESOLVED, id="R2-P6-unparsable-details-in-block"),
        pytest.param(E71_H + "<div></div><p title=\"x>y\n\n" + E71_S + "\n\n\">" + E71_B, R8_UNRESOLVED, id="R2-P7-open-attribute-quote-in-block"),
        pytest.param(E71_H + " <details \"x\">\n\n" + E71_S + E71_B, R8_UNRESOLVED, id="R2-indented-unparsable-block-start"),
        # The header ends at any line that may be a level-2 heading.
        pytest.param("# Title\n\n   ## Status\n\n" + E71_S + "\n\nprose\n", BELOW, id="R2-three-space-indented-h2"),
        pytest.param("# Title\n\n##\tStatus\n\n" + E71_S + "\n\nprose\n", BELOW, id="R2-tab-after-hashes-h2"),
        pytest.param("# Title\n\nStatus\n---\n\n" + E71_S + "\n\nprose\n", BELOW, id="R2-setext-h2"),
        pytest.param(E71_H + "<span>x</span>\n## Status\n\n" + E71_S + E71_B, BELOW, id="R2-h2-after-inline-html-paragraph"),
        # Placeholders are read with escapes and markup removed.
        pytest.param(_e71(E71_S + " \\{\\{signer\\}\\}"), TEMPLATE, id="R2-P8-backslash-escaped-braces"),
        pytest.param(_e71(E71_S + " said T*B*D"), TEMPLATE, id="R2-P9-emphasis-split-TBD"),
        # A control character with no void stem near it: VT and FF split a
        # link-reference title for Python but not for CommonMark.
        pytest.param(E71_H + "[r]: /u \"t\x0b\x0b" + E71_S + "\"" + E71_B, "line 3 holds the control character U+000B", id="R2-VT-in-link-reference-title"),
        pytest.param(E71_H + "[r]: /u \"t\x0c\x0c" + E71_S + "\"" + E71_B, "line 3 holds the control character U+000C", id="R2-FF-in-link-reference-title"),
    ],
)
def test_eo71e_r2_renderer_reading(brief: str, refusal: str | None) -> None:
    assert LINT.brief_stamp_refusal(brief, E71_DATE) == refusal


# Round 3: each row certified at the round-2 head, or certifies when the
# guard named beside it is broken. The renderer hides the stamp, shows it as
# code or below a level-2 heading, or shows a void word above the first
# heading.
E71_R3_FOOTNOTE = "the stamp payload holds a footnote reference (`[^`)"
E71_R3_IMAGE = "the stamp payload holds an image (`![`)"
E71_R3_STRIKE = "the stamp payload holds strikethrough (`~`)"


@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        # Void scan: a `## ` line after a fence the lint cannot place does not
        # end the header, so a void word a renderer shows above the first
        # heading is still read.
        pytest.param(E71_H + E71_S + "\n\n<div>\n```\n\n```\n## X\nThis brief is revoked.\n```\n```\n", _void("revok", 10), id="R3-Q2-html-block-fence-void-below-h2-line"),
        pytest.param(E71_H + E71_S + "\n\n- a\n\n  ```\nfoo\n```\n## X\nThis brief is withdrawn.\n```\n```\n", _void("withdr", 11), id="R3-Q1-list-item-fence-void-below-h2-line"),
        pytest.param(E71_H + E71_S + "\n\n## Body\n\nWithdrawn.\n\n- a\n\n  ```\nx\n  ```\n", None, id="R3-h2-above-uncertain-fence-still-ends-header"),
        # Closing fences: a closer followed by U+00A0 leaves the fence open; a
        # closer with an info string or shorter than its opener does not close.
        pytest.param(E71_H + "```\nx\n```" + E71_NBSP + "\n\n" + E71_S + "\n\n```" + E71_B, FENCED, id="R3-nbsp-closer-then-stamp-then-closer"),
        pytest.param(E71_H + "```\nx\n```" + E71_NBSP + "\n```\n<!--\n```\n```\n\n" + E71_S + E71_B, HIDDEN, id="R3-nbsp-closer-then-comment-outside-fence"),
        pytest.param(E71_H + "```\n``` x\n```\n<!--\n\n" + E71_S + "\n\n-->\n```\n```" + E71_B, HIDDEN, id="R3-Z3-closer-with-tail-does-not-close"),
        pytest.param(E71_H + "````\n```\n````\n<!--\n\n" + E71_S + "\n\n-->\n```\n```" + E71_B, HIDDEN, id="R3-Z4b-short-closer-does-not-close"),
        # The first fence the lint cannot place, not the last, fences the stamp.
        pytest.param(E71_H + "- a\n\n  ```\nx\n```\n\n" + E71_S + "\n\n```\n```" + E71_B, FENCED, id="R3-Z13-stamp-between-uncertain-fences"),
        # Header boundary: a bare `##`, the start of a setext run, and a
        # level-2 heading behind blockquote or list-item markers.
        pytest.param(E71_H + "##\n\n" + E71_S + E71_B, BELOW, id="R3-Z8-bare-hashes-h2"),
        pytest.param(E71_H + E71_S + "\nmore text\n---" + E71_B, BELOW, id="R3-Z7-stamp-starts-setext-run"),
        pytest.param(E71_H + "> ## Status\n\n" + E71_S + E71_B, BELOW, id="R3-blockquote-h2"),
        pytest.param(E71_H + ">## Status\n\n" + E71_S + E71_B, BELOW, id="R3-blockquote-no-space-h2"),
        pytest.param(E71_H + "- ## Status\n\n" + E71_S + E71_B, BELOW, id="R3-dash-list-item-h2"),
        pytest.param(E71_H + "* ## Status\n\n" + E71_S + E71_B, BELOW, id="R3-star-list-item-h2"),
        pytest.param(E71_H + "+ ## Status\n\n" + E71_S + E71_B, BELOW, id="R3-plus-list-item-h2"),
        pytest.param(E71_H + "1. ## Status\n\n" + E71_S + E71_B, BELOW, id="R3-ordered-list-item-h2"),
        pytest.param(E71_H + "1) ## Status\n\n" + E71_S + E71_B, BELOW, id="R3-ordered-paren-list-item-h2"),
        pytest.param(E71_H + "> - ## Status\n\n" + E71_S + E71_B, BELOW, id="R3-list-in-blockquote-h2"),
        pytest.param(E71_H + "- item\n\n" + E71_S + E71_B, None, id="R3-list-item-without-h2-certifies"),
        # Payload markup: a footnote reference or an image hides the signer,
        # and strikethrough shows the payload struck out.
        pytest.param(E71_H + f"**STATUS: RATIFIED {E71_DATE}** — [^Andrew] said yes" + E71_B + "\n[^Andrew]: x\n", E71_R3_FOOTNOTE, id="R3-Q3-footnote-reference-signer"),
        pytest.param(_e71(f"**STATUS: RATIFIED {E71_DATE}** — ![Andrew](x.png) said yes"), E71_R3_IMAGE, id="R3-image-alt-signer"),
        pytest.param(_e71(f"**STATUS: RATIFIED {E71_DATE}** — ~~Andrew said yes~~"), E71_R3_STRIKE, id="R3-Q4-struck-through-payload"),
    ],
)
def test_eo71e_r3_renderer_reading(brief: str, refusal: str | None) -> None:
    assert LINT.brief_stamp_refusal(brief, E71_DATE) == refusal


# Wide fail-closed rules. Outside sure code, any line that is `##` behind
# spaces, tabs, `>` or list markers ends the header, and so does a `-` or `=`
# underline behind the same below a text line; a stamp below either refuses.
# Any `~` in the payload refuses. Each refusing row certified at the
# round-3 head, or certifies when the guard named beside it is broken.
E71F_FOOTNOTE_BODY = "\n[^1]: x\n"
E71F_IMAGE_BODY = "\n[x]: y.png\n"


@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        # Header boundary: a level-2 heading in a list item's continuation
        # content, a nested list, a blockquote after a tab, a setext heading
        # inside a blockquote, and a heading the lint cannot tell from code.
        pytest.param(E71_H + "1.  item\n\n    ## Status\n\n" + E71_S + E71_B, BELOW, id="F-C1-list-continuation-four-spaces-h2"),
        pytest.param(E71_H + "- a\n\n  - b\n\n    ## Status\n\n" + E71_S + E71_B, BELOW, id="F-C2-nested-list-h2"),
        pytest.param(E71_H + "10.\n    ## Status\n\n" + E71_S + E71_B, BELOW, id="F-C3-blank-start-item-h2"),
        pytest.param(E71_H + "> \t## Status\n\n" + E71_S + E71_B, BELOW, id="F-C4-blockquote-tab-h2"),
        pytest.param(E71_H + "> Status\n> ---\n\n" + E71_S + E71_B, BELOW, id="F-C5-blockquote-setext-h2"),
        pytest.param(E71_H + ">  1.  a\n>\n>      ## Status\n\n" + E71_S + E71_B, BELOW, id="F-C10-list-in-blockquote-continuation-h2"),
        pytest.param(E71_H + "\t## Status\n\n" + E71_S + E71_B, BELOW, id="F-tab-indented-h2-refuses"),
        pytest.param(E71_H + "      ## Status\n\n" + E71_S + E71_B, BELOW, id="F-six-space-indented-h2-refuses"),
        pytest.param(E71_H + "- - ## Status\n\n" + E71_S + E71_B, BELOW, id="F-two-list-markers-h2"),
        pytest.param(E71_H + "2)\t## Status\n\n" + E71_S + E71_B, BELOW, id="F-ordered-paren-tab-h2"),
        pytest.param(E71_H + "Status\n===\n\n" + E71_S + E71_B, BELOW, id="F-setext-equals-underline"),
        pytest.param(E71_H + "> Status\n> ===\n\n" + E71_S + E71_B, BELOW, id="F-blockquote-setext-equals"),
        pytest.param(E71_H + "Status\n    ---\n\n" + E71_S + E71_B, BELOW, id="F-four-space-indented-underline"),
        pytest.param(E71_H + "Status\n-\n\n" + E71_S + E71_B, BELOW, id="F-one-dash-underline"),
        # Not a boundary: a level-3 heading, a `##` that runs into text, a
        # list item or blockquote without a heading, and a thematic break
        # after a blank line, which underlines nothing.
        pytest.param(E71_H + "1.  item\n\n    ### Status\n\n" + E71_S + E71_B, None, id="F-list-continuation-h3-certifies"),
        pytest.param(E71_H + "> ##Status\n\n" + E71_S + E71_B, None, id="F-hashes-into-text-certifies"),
        pytest.param(E71_H + "> quote\n\n" + E71_S + E71_B, None, id="F-blockquote-without-h2-certifies"),
        pytest.param(E71_H + "---\n\n" + E71_S + E71_B, None, id="F-thematic-break-after-blank-certifies"),
        pytest.param(E71_H + "--- x\n\n" + E71_S + E71_B, None, id="F-dashes-then-text-certifies"),
        pytest.param(_e71(E71_S, "", "```", "## code", "```"), None, id="F-fenced-h2-below-stamp-certifies"),
        pytest.param(E71_H + "```\n## code\n```\n\n" + E71_S + E71_B, None, id="F-fenced-h2-above-stamp-certifies"),
        # Strikethrough: any tilde in the payload refuses, single or double,
        # at the start or in the middle, escaped or not.
        pytest.param(_e71(E71_S + " ~said yes~"), E71_R3_STRIKE, id="F-S1-single-tilde-strike"),
        pytest.param(_e71(f"**STATUS: RATIFIED {E71_DATE}** — ~Andrew said yes~"), E71_R3_STRIKE, id="F-S1b-single-tilde-strike-at-start"),
        pytest.param(_e71(E71_S + " ~said yes in the session~"), E71_R3_STRIKE, id="F-S3-single-tilde-strike-mid"),
        pytest.param(_e71(E71_S + " said yes ~ in session"), E71_R3_STRIKE, id="F-lone-tilde"),
        pytest.param(_e71(E71_S + " said yes \\~ok"), E71_R3_STRIKE, id="F-escaped-tilde-over-refuses"),
        # Payload markup in the middle of the payload, not at its start.
        pytest.param(_e71(E71_S + " said yes ~~in session~~"), E71_R3_STRIKE, id="F-S2-mid-payload-double-tilde"),
        pytest.param(_e71(E71_S + " ![said yes][x]") + E71F_IMAGE_BODY, E71_R3_IMAGE, id="F-S4-mid-payload-image"),
        pytest.param(_e71(E71_S + " said yes[^1]") + E71F_FOOTNOTE_BODY, E71_R3_FOOTNOTE, id="F-S5-mid-payload-footnote"),
    ],
)
def test_eo71f_wide_rules(brief: str, refusal: str | None) -> None:
    assert LINT.brief_stamp_refusal(brief, E71_DATE) == refusal


# Round 2. A raw HTML `<h2` outside sure code ends the header like a `##`
# line. The void scan's header ends only at a column-zero `## ` (round 1's
# rule, restored in round 4), never at a line inside a fence or an HTML block
# or after the first fence the lint cannot place. Link syntax the lint cannot consume completely (a `](` or
# `][` left once the plain targets are removed: balanced parentheses, a title,
# a backslash) refuses on any line outside sure code and in the payload.
E71F_LINK_PAYLOAD = "the stamp payload holds link syntax the lint cannot read"


def _e71f_link_line(number: int) -> str:
    return f"line {number} holds link syntax the lint cannot read"


@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        # F1: an HTML level-2 heading above the stamp ends the header.
        pytest.param(E71_H + "<h2>Body</h2>\n\n" + E71_S + E71_B, BELOW, id="F1-html-h2-own-line"),
        pytest.param(E71_H + "x <h2>Body</h2>\n\n" + E71_S + E71_B, BELOW, id="F1-inline-html-h2"),
        pytest.param(E71_H + '<H2 id="s">Body</H2>\n\n' + E71_S + E71_B, BELOW, id="F1-upper-case-html-h2-with-attribute"),
        pytest.param(E71_H + "<h3>Body</h3>\n\n" + E71_S + E71_B, None, id="F1-html-h3-certifies"),
        pytest.param(E71_H + "```\n<h2>code</h2>\n```\n\n" + E71_S + E71_B, None, id="F1-fenced-html-h2-certifies"),
        # F2: body text below a blockquote or setext heading is still
        # void-scanned, since only a column-zero `## ` ends the scan: an
        # accepted fail-closed over-refusal (round 4). A void stem above a heading is read, and a
        # heading in a fence or an HTML block does not end the void scan.
        pytest.param(E71_H + E71_S + "\n\n> ## Body\n\nThis was withdrawn.\n", _void("withdr", 7), id="F2-body-after-blockquote-h2-over-refusal-accepted"),
        pytest.param(E71_H + E71_S + "\n\nBody\n---\n\nThis was withdrawn.\n", _void("withdr", 8), id="F2-body-after-setext-h2-over-refusal-accepted"),
        pytest.param(E71_H + E71_S + "\n\nwithdrawn\n\n> ## Body\n\nprose\n", "line 5 holds the void stem withdr", id="F2-header-void-above-blockquote-h2-refuses"),
        pytest.param(E71_H + E71_S + "\n\n```\n## code\n```\n\nwithdrawn" + E71_B, "line 9 holds the void stem withdr", id="F2-fenced-h2-does-not-end-void-scan"),
        pytest.param(E71_H + E71_S + "\n\n<div>\n## x\n</div>\n\nwithdrawn" + E71_B, "line 9 holds the void stem withdr", id="F2-html-block-h2-does-not-end-void-scan"),
        pytest.param(E71_H + E71_S + "\n\n- a\n\n  ```\n  x\n  ```\n\n## Body\n\nwithdrawn\n", "line 13 holds the void stem withdr", id="F2-h2-after-unplaced-fence-does-not-end-void-scan"),
        # F3: link syntax the lint cannot consume refuses by line.
        pytest.param(_e71(f"**STATUS: RATIFIED {E71_DATE}** — [](foo(Andrew))"), _e71f_link_line(3), id="F3-paren-destination-hides-signer"),
        pytest.param(_e71(E71_S + " said yes [with](foo(bar))drawn"), _e71f_link_line(3), id="F3-paren-destination-splits-void-stem"),
        pytest.param(E71_H + "Note [with](foo(bar))drawn.\n\n" + E71_S + E71_B, _e71f_link_line(3), id="F3-header-line-paren-destination"),
        pytest.param(_e71(E71_S) + "\n[a](b(c))\n", _e71f_link_line(9), id="F3-body-line-paren-destination"),
        pytest.param(_e71(f'**STATUS: RATIFIED {E71_DATE}** — [](x "a)Andrew")'), _e71f_link_line(3), id="F3-title-with-paren-hides-signer"),
        pytest.param(_e71(f"**STATUS: RATIFIED {E71_DATE}** — [][x\\]Andrew]") + "\n[x\\]Andrew]: y\n", _e71f_link_line(3), id="F3-escaped-bracket-reference-label"),
        pytest.param(_e71(E71_S + ' [said](x.md "t") yes'), _e71f_link_line(3), id="F3-link-title-over-refuses"),
        pytest.param(E71_H + "a ]<b></b>(x(y)) b\n\n" + E71_S + E71_B, _e71f_link_line(3), id="F3-link-opener-behind-html-tag-over-refuses"),
        pytest.param(_e71(E71_S + " said yes [here](x.md)"), None, id="F3-plain-link-certifies"),
        pytest.param(_e71(E71_S + " said yes [here][x]") + "\n[x]: y.md\n", None, id="F3-plain-reference-link-certifies"),
        pytest.param(_e71(E71_S, "", "```", "[a](b(c))", "```"), None, id="F3-fenced-paren-destination-certifies"),
    ],
)
def test_eo71f_r2_rules(brief: str, refusal: str | None) -> None:
    assert LINT.brief_stamp_refusal(brief, E71_DATE) == refusal


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("[](foo(Andrew))", id="F3-payload-paren-destination-hides-signer"),
        pytest.param("Andrew said yes [with](foo(bar))drawn", id="F3-payload-paren-destination-splits-void-stem"),
        pytest.param('[](x "a)Andrew")', id="F3-payload-title-with-paren-hides-signer"),
        pytest.param("[][x\\]Andrew]", id="F3-payload-escaped-bracket-reference-label"),
        # Round 3: only the read with backslash escapes removed sees `](`.
        pytest.param("[x]\\(y(Andrew))", id="G3-payload-escaped-paren-destination"),
    ],
)
def test_eo71f_r2_stamp_payload_unread_link(payload: str) -> None:
    line = f"**STATUS: RATIFIED {E71_DATE}** — {payload}"
    assert LINT.ratification_stamp_refusal(line, E71_DATE) == E71F_LINK_PAYLOAD


# Rounds 3 and 4. The void scan ends only at a column-zero `## ` line (round
# 1's rule, restored in round 4); every other heading-like line keeps it
# reading, while the stamp's position still reads the wide boundary. E71F_W is
# a void line read below the heading-like line, so each shape refuses on it by
# line.
E71F_W = "Withdrawn 2026-10-20."


def _e71f_after(block: str) -> str:
    """A valid stamp, then block, then E71F_W and E71_B."""
    return E71_H + E71_S + "\n\n" + block + E71F_W + E71_B


@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        # G1: lines the wide rule reads as headings that render as something
        # else keep the void scan reading.
        pytest.param(_e71f_after("    ## x\n\n"), _void("withdr", 7), id="G1-four-space-indented-h2-is-code"),
        pytest.param(_e71f_after("\t## x\n\n"), _void("withdr", 7), id="G1-tab-indented-h2-is-code"),
        pytest.param(_e71f_after("Notes\n=====\n\n"), _void("withdr", 8), id="G1-setext-level-one"),
        pytest.param(_e71f_after("Use `<h2>` tags.\n\n"), _void("withdr", 7), id="G1-html-h2-in-code-span"),
        pytest.param(_e71f_after("Use \\<h2> tags.\n\n"), _void("withdr", 7), id="G1-escaped-html-h2"),
        pytest.param(_e71f_after("Use \\<h2>x</h2> tags.\n\n"), _void("withdr", 7), id="G1-escaped-html-h2-then-closing-tag"),
        pytest.param(_e71f_after("- item\n---\n\n"), _void("withdr", 8), id="G1-thematic-break-after-list-item"),
        pytest.param(E71_H + E71_S + "\n\nWithdrawn, see `<h2>`." + E71_B, _void("withdr", 5), id="G1-void-word-beside-code-span-h2"),
        # The line that ends the void scan is read too.
        pytest.param(E71_H + E71_S + "\n\nWithdrawn, see <h2>x</h2>." + E71_B, _void("withdr", 5), id="G1-void-word-on-the-html-h2-line"),
        pytest.param(E71_H + E71_S + "\n\n## Withdrawn" + E71_B, _void("withdr", 5), id="G1-void-word-in-the-h2-line"),
        # A heading the lint cannot place: behind a fence in a container, an
        # indented or link-destination `<h2`, a code span across lines, and
        # underlines below lines that are not a plain paragraph.
        pytest.param(_e71f_after("> ```\n> ## x\n> ```\n\n"), _void("withdr", 9), id="G1-h2-in-blockquote-fence"),
        pytest.param(_e71f_after("- ```\n  ## x\n  ```\n\n") + "```\n", _void("withdr", 9), id="G1-h2-in-list-item-fence"),
        # A column-zero `## ` inside an open HTML element does not end the
        # void scan (round 5), so a withdrawal after the closed element refuses.
        pytest.param(_e71f_after("<details>\n\n## x\n\n</details>\n\n"), _void("withdr", 11), id="G1-h2-in-open-html-element"),
        pytest.param(_e71f_after("    <h2>x</h2>\n\n"), _void("withdr", 7), id="G1-four-space-indented-html-h2"),
        pytest.param(_e71f_after("[x]: <h2>\n\n"), _void("withdr", 7), id="G1-html-h2-as-link-destination"),
        pytest.param(_e71f_after("a `b\nc <h2>x</h2> d` e\n\n"), _void("withdr", 8), id="G1-html-h2-in-code-span-across-lines"),
        pytest.param(_e71f_after("| a |\n---\n\n"), _void("withdr", 8), id="G1-underline-below-table-like-line"),
        pytest.param(_e71f_after("***\n---\n\n"), _void("withdr", 8), id="G1-underline-below-thematic-break"),
        pytest.param(_e71f_after("> a\n---\n\n"), _void("withdr", 8), id="G1-underline-below-blockquote"),
        pytest.param(_e71f_after("# T\n---\n\n"), _void("withdr", 8), id="G1-underline-below-atx-heading"),
        pytest.param(_e71f_after("[x]: /u\n---\n\n"), _void("withdr", 8), id="G1-underline-below-link-reference-definition"),
        pytest.param(_e71f_after("Notes\n===\n---\n\n"), _void("withdr", 9), id="G1-underline-below-setext-level-one"),
        pytest.param(_e71f_after("- a\n\n  b\n---\n\n"), _void("withdr", 10), id="G1-underline-below-list-continuation"),
        pytest.param(_e71f_after("- a\n\n\tb\n---\n\n"), _void("withdr", 10), id="G1-underline-below-tab-list-continuation"),
        pytest.param(_e71f_after("<details>\n\nb</details>\n---\n\n"), _void("withdr", 10), id="G1-underline-below-line-in-open-html-element"),
        pytest.param("---\n\n" + E71_S + "\n\n" + E71F_W + E71_B, _void("withdr", 5), id="G1-underline-like-first-line"),
        pytest.param(_e71f_after("x\n\n---\n\n"), _void("withdr", 9), id="G1-thematic-break-after-blank"),
        pytest.param(_e71f_after("    > ## x\n\n"), _void("withdr", 7), id="G1-blockquote-h2-behind-four-spaces-is-code"),
        pytest.param(_e71f_after(">     ## x\n\n"), _void("withdr", 7), id="G1-h2-five-spaces-into-blockquote-is-code"),
        pytest.param(_e71f_after(">     <h2>x</h2>\n\n"), _void("withdr", 7), id="G1-html-h2-five-spaces-into-blockquote-is-code"),
        pytest.param(_e71f_after("a `b\nc <h2>x</h2> d\ne` f\n\n"), _void("withdr", 9), id="G1-html-h2-in-code-span-opened-above"),
        pytest.param(_e71f_after('[x]: /u\n"t <h2>"\n\n'), _void("withdr", 8), id="G1-html-h2-in-link-title-on-next-line"),
        pytest.param(_e71f_after("> [x]: <h2>\n\n"), _void("withdr", 7), id="G1-html-h2-in-blockquoted-link-reference"),
        pytest.param(_e71f_after("   [x]: <h2>\n\n"), _void("withdr", 7), id="G1-html-h2-in-indented-link-reference"),
        pytest.param(_e71f_after('See <a title="<h2>">x</a>.\n\n'), _void("withdr", 7), id="G1-html-h2-in-attribute-value"),
        pytest.param(_e71f_after('See <img alt="<h2>">.\n\n'), _void("withdr", 7), id="G1-html-h2-in-void-element-attribute-value"),
        pytest.param(_e71f_after("See <h3>x</h3> here.\n\n"), _void("withdr", 7), id="G1-html-h3-does-not-end-void-scan"),
        pytest.param(_e71f_after("x <details> <h2>y</h2> </details>\n\n"), _void("withdr", 7), id="G1-html-h2-inside-element-opened-on-its-line"),
        # An HTML `<h2` does not end the void scan, so body text below it is
        # read: an accepted fail-closed over-refusal (round 4). A column-zero `## ` still ends it.
        pytest.param(E71_H + E71_S + "\n\nSee <h2>x</h2> here.\n\nThis was withdrawn.\n", _void("withdr", 7), id="G1-inline-html-h2-over-refusal-accepted"),
        pytest.param(E71_H + E71_S + '\n\nSee <H2 id="s">x</H2> here.\n\nThis was withdrawn.\n', _void("withdr", 7), id="G1-upper-case-inline-html-h2-over-refusal-accepted"),
        pytest.param(E71_H + E71_S + "\n\nSee <b>x</b> <br> <span/> <h2>y</h2> here.\n\nThis was withdrawn.\n", _void("withdr", 7), id="G1-html-h2-after-closed-void-and-self-closed-tags-over-refusal-accepted"),
        pytest.param(E71_H + E71_S + "\n\n## Body\n\nThis was withdrawn.\n", None, id="G1-column-zero-h2-ends-void-scan"),
        # G2: link syntax only the normalized line shows refuses, and so does
        # link syntax only the raw line shows.
        pytest.param(_e71(E71_S) + "\nx [a&#93;(b(c)) y\n", _e71f_link_line(9), id="G2-entity-bracket-before-paren-destination"),
        pytest.param(_e71(E71_S) + "\nx [a]&#40;b(c)) y\n", _e71f_link_line(9), id="G2-entity-paren-after-bracket"),
        pytest.param(_e71(E71_S) + "\nx [a]" + E71_SHY + "(b(c)) y\n", _e71f_link_line(9), id="G2-soft-hyphen-between-bracket-and-paren"),
        pytest.param(_e71(E71_S) + "\nx [a]" + chr(0xFF08) + "b(c)) y\n", _e71f_link_line(9), id="G2-fullwidth-paren"),
        pytest.param(_e71(E71_S) + "\nx [a" + chr(0xFF3D) + "(b(c)) y\n", _e71f_link_line(9), id="G2-fullwidth-bracket"),
        pytest.param(_e71(E71_S) + "\nx [a](b&#41; y\n", _e71f_link_line(9), id="G2-raw-only-unclosed-destination"),
    ],
)
def test_eo71f_r3_sure_heading_and_link_reads(brief: str, refusal: str | None) -> None:
    assert LINT.brief_stamp_refusal(brief, E71_DATE) == refusal


# Round 4. The void scan's end is round 1's column-zero `## ` rule again, so
# none of these heading-like shapes ends it: an `<h2` in image alt text, and a
# setext or HTML heading whose later lines hold the void word.
@pytest.mark.parametrize(
    ("brief", "refusal"),
    [
        pytest.param(_e71f_after("See ![<h2>](x) here.\n\n"), _void("withdr", 7), id="H3-html-h2-in-image-alt"),
        pytest.param(_e71f_after("![a <h2>b</h2> c](x)\n\n"), _void("withdr", 7), id="H3-closed-html-h2-in-image-alt"),
        pytest.param(_e71f_after("![<h2>][r]\n\n") + "\n[r]: y.png\n", _void("withdr", 7), id="H3-html-h2-in-reference-image-alt"),
        pytest.param(_e71f_after("Notes\nWithdrawn\n---\n\n"), _void("withdr", 6), id="H3-void-word-on-second-setext-line"),
        pytest.param(_e71f_after("See <h2>x\nWithdrawn</h2>\n\n"), _void("withdr", 6), id="H3-void-word-on-second-inline-html-h2-line"),
        pytest.param(_e71f_after("x <h2>\nWithdrawn\n</h2>\n\n"), _void("withdr", 6), id="H3-void-word-inside-multi-line-html-h2"),
        # An escaped closing tag shows as text and keeps its element open
        # (round 5), so the `## ` below it does not end the void scan.
        pytest.param(_e71f_after("x <details>\n\\</details>\n## H\nWithdrawn\n\n"), _void("withdr", 8), id="H3-escaped-details-close-keeps-element-open"),
        # Only a column-zero `## ` ends the void scan: a level-3 heading, `##`
        # run into text and `##` then a tab do not.
        pytest.param(_e71f_after("### x\n\n"), _void("withdr", 7), id="H3-h3-does-not-end-void-scan"),
        pytest.param(_e71f_after("##x\n\n"), _void("withdr", 7), id="H3-hashes-into-text-do-not-end-void-scan"),
        pytest.param(_e71f_after("##\tx\n\n"), _void("withdr", 7), id="H3-hashes-then-tab-do-not-end-void-scan"),
        # Round 5. A column-zero `## ` inside an HTML element a renderer may
        # still hold open does not end the void scan, and a closing tag the
        # lint cannot be sure renders as a tag keeps its element open, so a
        # withdrawal after the closed element, inside it, or after an
        # ambiguous closing tag refuses.
        pytest.param(_e71f_after("<details><summary>s</summary>\n\n## x\n\n</details>\n\n"), _void("withdr", 11), id="I3-h2-in-open-details-with-summary"),
        pytest.param(_e71f_after("x <details>\n## x\n</details>\n\n"), _void("withdr", 9), id="I3-h2-in-inline-opened-details"),
        pytest.param(E71_H + E71_S + "\n\n<details>\n\n## H\n\n" + E71F_W + "\n\n</details>" + E71_B, _void("withdr", 9), id="I3-withdrawal-inside-open-details"),
        pytest.param(_e71f_after("x <details>\n\\</details>\n\n## H\n\n"), _void("withdr", 10), id="I3-escaped-close-keeps-details-open"),
        pytest.param(_e71f_after("x <details>\n`</details>`\n\n## H\n\n"), _void("withdr", 10), id="I3-inline-code-close-keeps-details-open"),
        # Other closing tags that may render as text keep the element open:
        # in a code span opened on the line above, in image alt text, in
        # math, in a table cell, in a list-item fence's info string or body,
        # and in indented code at the top level, behind a tab, in a
        # blockquote or in a list item.
        pytest.param(_e71f_after("x <details>\na `b\nc </details> d\ne` f\n\n## H\n\n"), _void("withdr", 12), id="I2-close-in-code-span-opened-above"),
        pytest.param(_e71f_after("x <details>\n![</details>](y)\n\n## H\n\n"), _void("withdr", 10), id="I2-close-in-image-alt"),
        pytest.param(_e71f_after("x <details>\n$</details>$\n\n## H\n\n"), _void("withdr", 10), id="I2-close-in-math"),
        pytest.param(_e71f_after("x <details>\n\n| a |\n| --- |\n| </details> |\n\n## H\n\n"), _void("withdr", 13), id="I2-close-in-table-cell"),
        pytest.param(_e71f_after("x <details>\n\n- ~~~ </details>\n\n## H\n\n"), _void("withdr", 11), id="I2-close-in-list-item-fence-info-string"),
        pytest.param(_e71f_after("x <details>\n\n- ~~~\n\n  </details>\n\n## H\n\n"), _void("withdr", 13), id="I2-close-in-list-item-fence-after-blank"),
        pytest.param(_e71f_after("x <details>\n\n    </details>\n\n## H\n\n"), _void("withdr", 11), id="I2-close-in-indented-code"),
        pytest.param(_e71f_after("x <details>\n\n\t</details>\n\n## H\n\n"), _void("withdr", 11), id="I2-close-in-tab-indented-code"),
        pytest.param(_e71f_after("x <details>\n\n>     </details>\n\n## H\n\n"), _void("withdr", 11), id="I2-close-in-blockquote-indented-code"),
        pytest.param(_e71f_after("x <details>\n\n-     </details>\n\n## H\n\n"), _void("withdr", 11), id="I2-close-in-list-item-indented-code"),
    ],
)
def test_eo71f_r4_column_zero_void_scan_end(brief: str, refusal: str | None) -> None:
    assert LINT.brief_stamp_refusal(brief, E71_DATE) == refusal


# Every stamped brief in the foundry roadmaps that certified at base 96d5c29c
# (computed once from the immutable brief bytes at this foundry commit: 33 of
# 39 stamped briefs) still certifies, apart from the briefs the data file names
# as expected refusals, each with the reason it refuses now.
BRIEF_CORPUS = Path(os.environ.get("EO71_BRIEF_CORPUS", Path.home() / "code/foundry/roadmaps"))
CORPUS_COMMIT = "6bf9c326b2e1bf2b254fd9b1231d69b98b9bd70b"
CORPUS_STAMP_RE = re.compile(r"\*\*STATUS: RATIFIED ([0-9]{4}-[0-9]{2}-[0-9]{2})\*\*")
# The brief names live in a data file, so this file names none of them.
CORPUS_DATA = Path(
    os.environ.get(
        "EO71_BRIEF_CORPUS_DATA", ROOT / "scripts/tests/fixtures/pre-seat-lint-corpus.json"
    )
)
# Only the toolkit holds this file: no export selection row ships it. A checkout
# that has it must have the data file too.
TOOLKIT_MARKER = ROOT / "scripts/dev/loop-seats-closure-selection.json"


def _corpus_data() -> tuple[tuple[str, ...], dict[str, str]]:
    """(names certified at base, name -> reason it refuses now) from CORPUS_DATA."""
    data = json.loads(CORPUS_DATA.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and set(data) == {"base_certified", "expected_refusals"}, (
        f"malformed brief corpus data: {CORPUS_DATA}: want base_certified and expected_refusals"
    )
    certified, refusals = data["base_certified"], data["expected_refusals"]
    assert isinstance(certified, list) and certified, (
        f"empty or malformed base_certified: {CORPUS_DATA}"
    )
    assert all(isinstance(name, str) and name for name in certified), (
        f"malformed name in base_certified: {CORPUS_DATA}"
    )
    assert len(set(certified)) == len(certified), f"duplicate in base_certified: {CORPUS_DATA}"
    assert isinstance(refusals, dict) and all(
        isinstance(reason, str) and reason for reason in refusals.values()
    ), f"malformed expected_refusals: {CORPUS_DATA}"
    return tuple(certified), refusals


def test_corpus_briefs_certifying_at_base_still_certify() -> None:
    # Read before the corpus is looked for, so a bad data file fails everywhere.
    if not os.path.lexists(CORPUS_DATA):
        # A plain bool, so a failure does not print the environment.
        overridden = "EO71_BRIEF_CORPUS_DATA" in os.environ
        assert not overridden, (
            f"EO71_BRIEF_CORPUS_DATA names an absent file: {CORPUS_DATA}"
        )
        assert not os.path.lexists(TOOLKIT_MARKER), (
            f"brief corpus data missing from the toolkit: {CORPUS_DATA}"
        )
        pytest.skip(f"brief corpus data absent: {CORPUS_DATA} (set EO71_BRIEF_CORPUS_DATA)")
    base_certified, expected_refusals = _corpus_data()
    if not BRIEF_CORPUS.is_dir():
        pytest.skip(f"brief corpus absent: {BRIEF_CORPUS} (set EO71_BRIEF_CORPUS)")
    repo = BRIEF_CORPUS.parent
    commit = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"{CORPUS_COMMIT}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if commit.returncode != 0:
        pytest.skip(f"brief corpus commit absent: {CORPUS_COMMIT} in {repo}")

    stamped = {}
    for name in base_certified:
        object_name = f"{CORPUS_COMMIT}:{BRIEF_CORPUS.name}/{name}"
        shown = subprocess.run(
            ["git", "-C", str(repo), "show", object_name],
            capture_output=True,
            text=True,
            check=False,
        )
        assert shown.returncode == 0, (
            f"pinned brief absent: {object_name}: {shown.stderr.strip()}"
        )
        brief = shown.stdout
        if stamp := CORPUS_STAMP_RE.search(brief):
            stamped[name] = (brief, stamp.group(1))
    assert set(expected_refusals) <= set(base_certified)
    assert sorted(set(base_certified) - set(stamped)) == []
    unexpected = {}
    for name in base_certified:
        refusal = LINT.brief_stamp_refusal(*stamped[name])
        if (refusal is None) == (name in expected_refusals):
            unexpected[name] = refusal
    assert unexpected == {}


def test_corpus_test_fails_when_named_data_file_is_absent(tmp_path: Path) -> None:
    # The inner run takes no pytest options or worker settings from the outer one.
    env = {
        name: value
        for name, value in os.environ.items()
        if name != "PYTEST_ADDOPTS" and not name.startswith("PYTEST_XDIST_")
    }
    absent = tmp_path / "absent.json"
    env["EO71_BRIEF_CORPUS_DATA"] = str(absent)
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         f"{__file__}::test_corpus_briefs_certifying_at_base_still_certify"],
        cwd=ROOT, env=env, capture_output=True, text=True, check=False, timeout=120,
    )
    assert done.returncode == 1, done.stdout
    raised = f"AssertionError: EO71_BRIEF_CORPUS_DATA names an absent file: {absent}"
    assert raised in done.stdout


@pytest.mark.parametrize(
    ("line", "token"),
    [
        pytest.param("Status RATIFIEDx", False, id="C20-letter-after-upper-word"),
        pytest.param("Status JSONschema", False, id="C20-mixed-case-word"),
        pytest.param("statuses", False, id="C24-statuses"),
        pytest.param("status quo", False, id="C24-status-quo"),
        pytest.param("**status:** rejected", True, id="C22-lower-case-colon"),
        pytest.param("The PR status: green", True, id="C23-mid-line-colon"),
        pytest.param(RATIFIED_STAMP, True, id="C21-fixture-stamp"),
        pytest.param(
            '**STATUS: RATIFIED 2026-09-08** — Andrew, structured-election(AskUserQuestion): '
            'elected "Ratify the sample plan (Recommended)" · …',
            True, id="C21-live-stamp-shape",
        ),
        pytest.param(
            _stamp(payload='Andrew: "Ratify the sample plan" · I stamp STATUS: RATIFIED 2026-03-04'),
            True, id="C21-stamp-with-status-in-payload",
        ),
    ],
)
def test_status_token_reads_text_not_markdown(line: str, token: bool) -> None:
    assert (LINT.STATUS_TOKEN_RE.search(line) is not None) is token


@pytest.mark.parametrize(
    ("line", "refusal"),
    [
        pytest.param(RATIFIED_STAMP, None, id="F4-line-ending"),
        pytest.param(RATIFIED_STAMP.rstrip() + "   \r\n", None, id="F4-trailing-space-crlf"),
        pytest.param(" " + RATIFIED_STAMP, NOT_THE_STAMP, id="F1-one-space"),
    ],
)
def test_stamp_grammar_drops_only_the_line_ending(line: str, refusal: str | None) -> None:
    assert LINT.ratification_stamp_refusal(line, "2026-03-04") == refusal


@pytest.mark.parametrize(
    ("status", "refusal"),
    [
        pytest.param(_then(R4_WITHDRAWAL), _void("withdr", 4), id="A1-F2-r4-withdrawal"),
        pytest.param(
            _then(R3_WITHDRAWAL), _void("withdr", 4), id="A5-F3-odd-code-run-before-bold"
        ),
        pytest.param(
            _stamp(payload='Andrew, in session: "Ratify the sample plan." Withdrawn 2026-10-20.'),
            _void("withdr", 3), id="prior-payload-withdrawn",
        ),
        pytest.param("Status: WITHDRAWN\n", _void("withdr", 3), id="prior-plain-status-only"),
        pytest.param(
            _then("Note: **_STATUS:_ WITHDRAWN**"), _void("withdr", 4),
            id="prior-italic-inside-bold",
        ),
        pytest.param(
            _then("***STATUS: WITHDRAWN***"), _void("withdr", 4), id="prior-bold-italic"
        ),
        pytest.param(
            _then("- [x] STATUS: WITHDRAWN"), _void("withdr", 4), id="prior-checked-task"
        ),
        pytest.param(
            _then("* [ ] STATUS: WITHDRAWN"), _void("withdr", 4), id="prior-open-task"
        ),
    ],
)
def test_withdrawn_ratification_gets_no_exemption(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    status: str,
    refusal: str,
) -> None:
    repo = _ratified_repo(tmp_path)
    _restamp(repo / MODEL_POOL_BRIEF, status)
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU"
    )
    assert calls == "2", f"a withdrawn ratification certified at the derive pass: {status!r}"
    assert artifact["confirm"] is not None
    assert "ratification-token trigger" in artifact["reason"]
    assert artifact["ratified_brief"] == {
        "exempt": False,
        "refusal": f"{refusal}: {MODEL_POOL_BRIEF}",
    }


def test_each_run_rechecks_ratification_withdrawal(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    repo = _ratified_repo(tmp_path)
    first, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU"
    )
    assert calls == "2"
    assert first["verdict"] == "CERTIFIED"

    _restamp(repo / MODEL_POOL_BRIEF, _then(R4_WITHDRAWAL))
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU"
    )
    assert calls == "4", "the next run did not reclassify after the withdrawal"
    assert "ratification-token trigger" in artifact["reason"]
    assert artifact["ratified_brief"] == {
        "exempt": False,
        "refusal": f"{_void('withdr', 4)}: {MODEL_POOL_BRIEF}",
    }


def test_subprocess_clock_pin_fixes_the_lint_date(tmp_path: Path) -> None:
    # The subprocess ratification cases reach their date through this pin, so
    # a run that straddles local midnight sees the same day throughout.
    proc = subprocess.run(
        [sys.executable, "-c", "import datetime; print(datetime.date.today())"],
        env={**os.environ, **_clock_pin_env(tmp_path, "2026-03-04")},
        capture_output=True, text=True, check=True,
    )
    assert proc.stdout.strip() == "2026-03-04"


def test_ratification_subprocess_case_uses_clock_pin(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    _ratified_repo(tmp_path)
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU", today="2000-01-01"
    )
    assert calls == "2", (
        "the subprocess ignored its pinned date and honoured a future stamp"
    )
    assert artifact["ratified_brief"] == {
        "exempt": False,
        "refusal": (
            "the stamp date 2026-03-04 is later than today: "
            f"{MODEL_POOL_BRIEF}"
        ),
    }


def test_stamp_date_check_reads_the_lint_date_not_the_wall_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _WallClock(datetime.date):
        @classmethod
        def today(cls) -> datetime.date:
            return datetime.date(2026, 12, 25)

    monkeypatch.setattr(LINT, "date", _WallClock)
    monkeypatch.setattr(LINT, "_today", lambda: datetime.date(2026, 3, 4))
    assert LINT.ratification_stamp_refusal(
        _stamp(day="2026-03-05"), "2026-03-05"
    ) == "the stamp date 2026-03-05 is later than today"


@pytest.mark.parametrize(
    ("stamp_date", "origin_date"),
    [
        pytest.param("2026-03-03", "2026-03-04", id="stamp-earlier"),
        pytest.param("2026-03-04", "2026-03-05", id="origin-later"),
    ],
)
def test_ratified_status_with_another_date_gets_no_exemption(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    stamp_date: str,
    origin_date: str,
) -> None:
    repo = _ratified_repo(tmp_path)
    _restamp(repo / MODEL_POOL_BRIEF, _stamp(day=stamp_date))
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68",
        _ek68_block(_citation_origin(date=origin_date)), "BAU",
    )
    assert calls == "2", (
        f"a status ratified {stamp_date} certified a citation dated {origin_date}"
    )
    assert "ratification-token trigger" in artifact["reason"]


@pytest.mark.parametrize(
    "stamped",
    [
        pytest.param("2999-01-01", id="future-date"),
        pytest.param("2026-02-30", id="not-a-date"),
    ],
)
def test_ratified_status_needs_a_real_date_not_later_than_today(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path, stamped: str
) -> None:
    repo = _ratified_repo(tmp_path)
    _restamp(repo / MODEL_POOL_BRIEF, _stamp(day=stamped))
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68",
        _ek68_block(_citation_origin(date=stamped)), "BAU",
    )
    assert calls == "2", f"a status ratified {stamped} was honoured"
    assert "ratification-token trigger" in artifact["reason"]


def test_unreadable_cited_brief_gets_no_exemption(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    repo = _ratified_repo(tmp_path)
    cited = repo / MODEL_POOL_BRIEF
    cited.chmod(0)
    try:
        artifact, calls, _ = _run_ratification_case(
            fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU"
        )
    finally:
        cited.chmod(0o644)
    assert calls == "2", "an unreadable cited brief skipped the confirm pass"
    assert "ratification-token trigger" in artifact["reason"]


@pytest.mark.parametrize(
    "change", ["cited-file-edited", "cited-file-deleted", "cited-file-unreadable"]
)
def test_each_run_reads_the_cited_brief(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path, change: str
) -> None:
    repo = _ratified_repo(tmp_path)
    first, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU"
    )
    assert calls == "2"
    assert first["verdict"] == "CERTIFIED"

    cited = repo / MODEL_POOL_BRIEF
    if change == "cited-file-edited":
        _restamp(cited, _stamp(status="DRAFT"))
    elif change == "cited-file-deleted":
        cited.unlink()
    else:
        cited.chmod(0)
    try:
        artifact, calls, _ = _run_ratification_case(
            fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU"
        )
    finally:
        if cited.exists():
            cited.chmod(0o644)
    assert calls == "4", f"the next run did not reclassify after the cited brief changed: {change}"
    assert "ratification-token trigger" in artifact["reason"]
    assert artifact["ratified_brief"]["exempt"] is False
    assert artifact["ratified_brief"]["refusal"] != first["ratified_brief"]["refusal"]


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(" Edited wording.", id="rule-edited"),
        pytest.param(None, id="rule-removed"),
    ],
)
def test_each_run_reads_the_ratified_brief_rule(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    edit: str | None,
) -> None:
    _ratified_repo(tmp_path)
    wording = f"{RULE_LEAD} Fixture wording: cite the brief by path and date."
    script = _isolated_lint(tmp_path, f"## Heading\n\n{wording}\n")
    first, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU", script=script
    )
    assert calls == "2"
    assert first["verdict"] == "CERTIFIED"

    rule = tmp_path / "toolkit" / RULE_SOURCE
    rule.write_text(
        "## Heading\n\nNo rule here.\n" if edit is None
        else f"## Heading\n\n{wording}{edit}\n",
        encoding="utf-8",
    )
    _, calls, prompts = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU", script=script
    )
    assert calls == "4"
    derive = (prompts / "3.txt").read_text()
    confirm = (prompts / "4.txt").read_text()
    if edit is None:
        assert confirm == derive, "removed rule still reached the confirm pass"
    else:
        assert confirm.endswith(f"\n{wording[2:]}{edit}\n"), (
            "edited rule did not reach the confirm pass"
        )


def test_summary_records_the_lint_source_digest(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    _ratified_repo(tmp_path)
    wording = f"{RULE_LEAD} Fixture wording: cite the brief by path and date."
    script = _isolated_lint(tmp_path, f"## Heading\n\n{wording}\n")
    artifact, calls, _ = _run_ratification_case(
        fixture_paths, tmp_path, "EK68", EK68_BLOCK, "BAU", script=script
    )
    assert calls == "2"
    assert artifact["verdict"] == "CERTIFIED"
    summary_path = next(fixture_paths[1].glob("lint-summary.*.json"))
    summary = json.loads(summary_path.read_text())
    assert summary["semantic_sources"]["lint_source"]["sha256"] == (
        hashlib.sha256(script.read_bytes()).hexdigest()
    )


def test_future_stamp_refusal_changes_when_its_date_arrives(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _ratified_repo(tmp_path)
    _restamp(repo / MODEL_POOL_BRIEF, _stamp(day="2026-03-05"))
    sot, scratch, _, classifier = fixture_paths
    sot.write_text(
        _ratification_sot(
            "EK68", _ek68_block(_citation_origin(date="2026-03-05")), "BAU"
        ),
        encoding="utf-8",
    )
    counter = tmp_path / "count"
    monkeypatch.setenv("LINT_COUNTER", str(counter))
    argv = [
        "--item", "EK68", "--db", str(_spec_db(sot, "EK68")), "--classify",
        "--scratch", str(scratch),
        "--linter-command", f"{sys.executable} {classifier} clean",
        "--confirm-command", f"{sys.executable} {classifier} clean",
        "--enum-reference", str(LINT.CONTRACT_ENUMS_PATH),
        "--standard", str(LINT.CONTRACT_ENUMS_PATH),
    ]
    clock = {"today": datetime.date(2026, 3, 4)}

    class _FixedClock(datetime.date):
        @classmethod
        def today(cls) -> datetime.date:
            return clock["today"]

    monkeypatch.setattr(LINT, "date", _FixedClock)
    source = _unit_sot(repo)
    origin = _citation_origin(date="2026-03-05")
    assert LINT.ratified_brief_refusal(origin, repo, source) is not None
    assert LINT.main(argv) == 0
    artifact = _artifact_from_stdout(capsys.readouterr().out, "EK68")
    assert counter.read_text() == "2"
    assert artifact["ratified_brief"] == {
        "exempt": False,
        "refusal": f"the stamp date 2026-03-05 is later than today: {MODEL_POOL_BRIEF}",
    }

    clock["today"] = datetime.date(2026, 3, 5)
    assert LINT.ratified_brief_refusal(origin, repo, source) is None
    assert LINT.main(argv) == 0
    artifact = _artifact_from_stdout(capsys.readouterr().out, "EK68")
    assert counter.read_text() == "4"
    assert artifact["ratified_brief"]["exempt"] is False
    assert artifact["confirm"]["intent"] == "CONFIRMED"
    assert artifact["verdict"] == "CERTIFIED"


def _adr_sot(*optional: str, origin: str = 'verbatim-Andrew "I accept ADR 0035." (fixture)') -> str:
    table = [
        "| # | Item | Who | Size | Source | Constraints / gate |",
        "|---|---|---|---|---|---|",
        "| A1 | Item A1 | agent | S | ADR | **full** (MC-2 — fixture). TAG: RECORDS — test |",
    ]
    contract = [
        "",
        "**A1**",
        "contract: v3",
        "INTENT: CONFIRMED",
        f"ORIGIN: {origin}",
        *optional,
        "GOAL: OBLIGATION — fixture",
        "OUTCOME: accepted follow-up is implemented ⊢ runnable (fixture)",
        "QUESTIONS: none",
        "DECISIONS: none yet",
    ]
    return "\n".join(table + contract) + "\n"


def _adr_foundry(
    root: Path,
    *,
    accepted: bool = True,
    items: tuple[str, ...] = ("EL4",),
    status: str | None = None,
) -> Path:
    decisions = root / "decisions"
    roadmaps = root / "roadmaps"
    standards = root / "standards"
    decisions.mkdir(parents=True)
    roadmaps.mkdir()
    standards.mkdir()
    status = status if status is not None else ("accepted" if accepted else "proposed")
    (decisions / "0035-layout.md").write_text(
        f"# 0035 — Layout\n\n**Status:** {status}\n\n"
        "Follow-ups in `roadmaps/layout.md`.\n",
        encoding="utf-8",
    )
    (roadmaps / "layout.md").write_text(
        "# Layout (ADR 0035)\n\n"
        + "\n\n".join(f"### Ticket: {item} — fixture" for item in items)
        + "\n",
        encoding="utf-8",
    )
    return root


def _run_adr_case(
    fixture_paths: tuple[Path, Path, Path, Path],
    root: Path,
    text: str,
    *,
    initial: str = "clean",
    confirm: str = "clean",
    counter: Path | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(text, encoding="utf-8")
    env = {**os.environ, "HARNESS_ROOT": str(root)}
    if counter is not None:
        env["LINT_COUNTER"] = str(counter)
    before = set(scratch.glob("lint-A1.*.json"))
    proc = _run(
        sot,
        scratch,
        standard,
        classifier,
        env=env,
        initial=initial,
        confirm=confirm,
        drift_standard=LINT.CONTRACT_ENUMS_PATH,
    )
    created = set(scratch.glob("lint-A1.*.json")) - before
    assert len(created) == 1
    return proc, created.pop()


def test_matching_structured_adr_follow_up_certifies(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    proc, artifact_path = _run_adr_case(
        fixture_paths,
        root,
        _adr_sot("adr: 0035", "follow_up: EL4"),
        initial="unresolved",
        confirm="unresolved",
    )
    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "CERTIFIED"
    assert artifact["adr_origin"]["state"] == "CERTIFIED"
    assert artifact["reason"].startswith("structured ADR origin certified")


def test_real_roadmap_ticket_heading_shapes_resolve_only_identifier_tokens(
    tmp_path: Path,
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    (root / "roadmaps" / "layout.md").write_text(
        "# Layout (ADR 0035)\n\n"
        "### Ticket: EL4 — fixture\n"
        "### Ticket: EL-G1 — fixture\n"
        "### Ticket: EL6-P1 — fixture\n"
        "### Ticket: PR2a — fixture\n"
        "### Ticket: PR-G1 — fixture\n"
        "### Ticket: state-ledger SL1 — fixture\n"
        "### Ticket: state-ledger SL9a — fixture\n"
        "### Ticket: rooms R13a — fixture\n"
        "### Ticket: migrate chart-wave skill to state ledger\n",
        encoding="utf-8",
    )

    evidence = LINT.resolve_adr_origin(
        {"adr": "0035", "follow_up": "EL4"},
        decisions=root / "decisions",
        roadmaps=root / "roadmaps",
    )

    assert evidence.state == "CERTIFIED"
    assert evidence.resolved_follow_ups == (
        "EL-G1",
        "EL4",
        "EL6-P1",
        "PR-G1",
        "PR2a",
        "R13a",
        "SL1",
        "SL9a",
    )


def test_fenced_ticket_heading_does_not_resolve(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    root = _adr_foundry(tmp_path / "foundry", items=())
    (root / "roadmaps" / "layout.md").write_text(
        "# Layout (ADR 0035)\n\n~~~markdown\n"
        "### Ticket: EVIL\n### Ticket: EL4\n~~~\n",
        encoding="utf-8",
    )
    proc, artifact_path = _run_adr_case(
        fixture_paths, root, _adr_sot("adr: 0035", "follow_up: EVIL")
    )

    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "PARKED"
    assert artifact["adr_origin"]["resolved_follow_ups"] == []


def test_fenced_accepted_status_does_not_override_real_proposed_status(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    (root / "decisions" / "0035-layout.md").write_text(
        "# 0035 — Layout\n\n```markdown\n**Status:** accepted\n```\n\n"
        "**Status:** proposed\n",
        encoding="utf-8",
    )
    proc, artifact_path = _run_adr_case(
        fixture_paths, root, _adr_sot("adr: 0035", "follow_up: EL4")
    )

    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "PARKED"
    assert "status: proposed" in artifact["reason"]


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        (("adr: 0035", "follow_up: EL9"), "not in ADR 0035's follow-up list"),
        (("adr: 9999", "follow_up: EL4"), "unknown ADR 9999"),
        (("adr: 0035",), "missing follow_up"),
        (("follow_up: EL4",), "missing adr"),
    ],
)
def test_structured_adr_origin_mismatch_parks(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    lines: tuple[str, ...],
    reason: str,
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    proc, artifact_path = _run_adr_case(fixture_paths, root, _adr_sot(*lines))
    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "PARKED"
    assert reason in artifact["reason"]


def test_follow_up_belonging_to_a_different_adr_parks(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    (root / "decisions" / "0036-other.md").write_text(
        "# 0036 — Other\n\n**Status:** accepted\n\n"
        "Follow-ups in `roadmaps/other.md`.\n",
        encoding="utf-8",
    )
    (root / "roadmaps" / "other.md").write_text(
        "# Other (ADR 0036)\n\n### Ticket: OT1 — belongs to 0036\n",
        encoding="utf-8",
    )
    proc, artifact_path = _run_adr_case(
        fixture_paths, root, _adr_sot("adr: 0035", "follow_up: OT1")
    )
    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "PARKED"
    assert "follow_up OT1 is not in ADR 0035's follow-up list" in artifact["reason"]
    assert artifact["adr_origin"]["resolved_follow_ups"] == ["EL4"]


def test_negating_follow_up_line_does_not_import_a_foreign_roadmap(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    (root / "decisions" / "0035-layout.md").write_text(
        "# 0035 — Layout\n\n**Status:** accepted\n\n"
        "This is not a follow-up of `roadmaps/other.md`.\n",
        encoding="utf-8",
    )
    (root / "roadmaps" / "other.md").write_text(
        "# Other (ADR 0036)\n\n### Ticket: OT1 — foreign\n",
        encoding="utf-8",
    )
    proc, artifact_path = _run_adr_case(
        fixture_paths, root, _adr_sot("adr: 0035", "follow_up: OT1")
    )

    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "PARKED"
    assert artifact["adr_origin"]["resolved_follow_ups"] == ["EL4"]


def test_only_a_first_line_h1_can_declare_the_adr(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    (root / "roadmaps" / "layout.md").write_text(
        "Preface\n# Layout (ADR 0035)\n\n### Ticket: EL4 — fixture\n",
        encoding="utf-8",
    )
    proc, artifact_path = _run_adr_case(
        fixture_paths, root, _adr_sot("adr: 0035", "follow_up: EL4")
    )

    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "PARKED"
    assert "no roadmap declares ADR 0035" in artifact["reason"]


@pytest.mark.parametrize("follow_up", ["EL4", "INJECT1"])
def test_duplicate_roadmap_declaration_parks_every_follow_up(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    follow_up: str,
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    (root / "roadmaps" / "duplicate.md").write_text(
        "# Duplicate (ADR 0035)\n\n### Ticket: INJECT1 — fixture\n",
        encoding="utf-8",
    )
    proc, artifact_path = _run_adr_case(
        fixture_paths, root, _adr_sot("adr: 0035", f"follow_up: {follow_up}")
    )

    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "PARKED"
    assert (
        "ambiguous: 2 roadmaps declare ADR 0035: duplicate.md, layout.md"
        in artifact["reason"]
    )


def test_ambiguous_roadmap_names_contribute_to_adr_origin_digest(
    tmp_path: Path,
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    duplicate = root / "roadmaps" / "duplicate.md"
    duplicate.write_text(
        "# Duplicate (ADR 0035)\n\n### Ticket: EL4 — fixture\n",
        encoding="utf-8",
    )
    contract = {"adr": "0035", "follow_up": "EL4"}

    before = LINT.resolve_adr_origin(
        contract, decisions=root / "decisions", roadmaps=root / "roadmaps"
    )
    duplicate.rename(root / "roadmaps" / "renamed.md")
    after = LINT.resolve_adr_origin(
        contract, decisions=root / "decisions", roadmaps=root / "roadmaps"
    )

    assert before.state == after.state == "INVALID"
    assert before.resolved_follow_ups == after.resolved_follow_ups == ("EL4",)
    assert before.digest != after.digest


@pytest.mark.parametrize("follow_up", ["PR1", "PR-G1"])
def test_project_registry_roadmap_declares_adr_0036_follow_ups(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    follow_up: str,
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    (root / "decisions" / "0036-project-registry.md").write_text(
        "# 0036 — Project registry\n\n**Status:** accepted\n",
        encoding="utf-8",
    )
    (root / "roadmaps" / "project-registry.md").write_text(
        "# Project registry and workspaces (ADR 0036)\n\n"
        "### Ticket: PR1 — fixture\n\n### Ticket: PR-G1 — fixture\n",
        encoding="utf-8",
    )
    proc, artifact_path = _run_adr_case(
        fixture_paths,
        root,
        _adr_sot(
            "adr: 0036",
            f"follow_up: {follow_up}",
            origin='verbatim-Andrew "I accept ADR 0036." (fixture)',
        ),
    )

    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "CERTIFIED"
    assert artifact["adr_origin"]["resolved_follow_ups"] == ["PR-G1", "PR1"]


def test_unaccepted_adr_parks(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    root = _adr_foundry(tmp_path / "foundry", accepted=False)
    proc, artifact_path = _run_adr_case(
        fixture_paths, root, _adr_sot("adr: 0035", "follow_up: EL4")
    )
    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "PARKED"
    assert "ADR 0035 is not accepted" in artifact["reason"]


@pytest.mark.parametrize(
    "status",
    [
        "Accepted (superseded by 0041)",
        "accepted but rejected after review",
        "ACCEPTED — deprecated",
    ],
)
def test_disqualified_accepted_status_parks(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path, status: str
) -> None:
    root = _adr_foundry(tmp_path / "foundry", status=status)
    proc, artifact_path = _run_adr_case(
        fixture_paths, root, _adr_sot("adr: 0035", "follow_up: EL4")
    )

    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "PARKED"
    assert f"status: {status}" in artifact["reason"]


def test_acceptance_prose_without_structured_fields_does_not_certify(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    proc, artifact_path = _run_adr_case(
        fixture_paths,
        root,
        _adr_sot(),
        initial="unresolved",
        confirm="unresolved",
    )
    assert proc.returncode == 0, proc.stderr
    artifact = json.loads(artifact_path.read_text())
    assert artifact["verdict"] == "PARKED"
    assert artifact["adr_origin"]["state"] == "ABSENT"


def test_each_run_tracks_resolved_follow_up_list_in_both_directions(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    root = _adr_foundry(tmp_path / "foundry", items=("EL9",))
    counter = tmp_path / "calls"
    text = _adr_sot("adr: 0035", "follow_up: EL4")
    first, artifact_path = _run_adr_case(
        fixture_paths, root, text, counter=counter
    )
    assert first.returncode == 0, first.stderr
    assert json.loads(artifact_path.read_text())["verdict"] == "PARKED"
    assert not counter.exists()

    roadmap = root / "roadmaps" / "layout.md"
    roadmap.write_text(
        "# Layout (ADR 0035)\n\n### Ticket: EL4 — fixed\n", encoding="utf-8"
    )
    second, artifact_path = _run_adr_case(fixture_paths, root, text, counter=counter)
    assert second.returncode == 0, second.stderr
    assert json.loads(artifact_path.read_text())["verdict"] == "CERTIFIED"
    assert counter.read_text() == "1"

    roadmap.write_text(
        "# Layout (ADR 0035)\n\n"
        "### Ticket: EL4 — fixed\n\n### Ticket: EL9 — added\n",
        encoding="utf-8",
    )
    third, artifact_path = _run_adr_case(fixture_paths, root, text, counter=counter)
    assert third.returncode == 0, third.stderr
    assert json.loads(artifact_path.read_text())["verdict"] == "CERTIFIED"
    assert counter.read_text() == "2"

    roadmap.write_text(
        "# Layout (ADR 0035)\n\n### Ticket: EL9 — removed EL4\n",
        encoding="utf-8",
    )
    fourth, artifact_path = _run_adr_case(fixture_paths, root, text, counter=counter)
    assert fourth.returncode == 0, fourth.stderr
    assert json.loads(artifact_path.read_text())["verdict"] == "PARKED"
    assert counter.read_text() == "2"


def test_each_run_tracks_duplicate_roadmap_declarations_in_both_directions(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    root = _adr_foundry(tmp_path / "foundry")
    duplicate = root / "roadmaps" / "duplicate.md"
    duplicate.write_text(
        "# Duplicate (ADR 0035)\n\n### Ticket: INJECT1 — fixture\n",
        encoding="utf-8",
    )
    counter = tmp_path / "calls"
    text = _adr_sot("adr: 0035", "follow_up: EL4")

    first, artifact_path = _run_adr_case(
        fixture_paths, root, text, counter=counter
    )
    assert first.returncode == 0, first.stderr
    assert json.loads(artifact_path.read_text())["verdict"] == "PARKED"
    assert not counter.exists()

    duplicate.unlink()
    second, artifact_path = _run_adr_case(fixture_paths, root, text, counter=counter)
    assert second.returncode == 0, second.stderr
    assert json.loads(artifact_path.read_text())["verdict"] == "CERTIFIED"
    assert counter.read_text() == "1"

    duplicate.write_text(
        "# Duplicate (ADR 0035)\n\n### Ticket: INJECT1 — fixture\n",
        encoding="utf-8",
    )
    third, artifact_path = _run_adr_case(fixture_paths, root, text, counter=counter)
    assert third.returncode == 0, third.stderr
    assert json.loads(artifact_path.read_text())["verdict"] == "PARKED"
    assert counter.read_text() == "1"


def test_malformed_stated_tag_does_not_crash_lint(
    fixture_paths: tuple[Path, Path, Path, Path]
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    table = [
        "| # | Item | Who | Size | Source | Constraints / gate |",
        "|---|---|---|---|---|---|",
        "| T1 | Item T1 | agent | S | elected source | **full** (MC-2 — fixture). Missing tag tail |",
    ]
    contracts = [
        "",
        "**T1**",
        "contract: v3",
        "INTENT: CONFIRMED",
        'ORIGIN: verbatim-Andrew "Build T1 with option A" (fixture)',
        "GOAL: OBLIGATION — tag test",
        "OUTCOME: behavior ⊢ runnable (fixture)",
        "QUESTIONS: none",
        "DECISIONS: none yet",
    ]
    sot.write_text("\n".join(table + contracts) + "\n", encoding="utf-8")
    proc = _run(
        sot, scratch, standard, classifier, queue="T1",
        drift_standard=LINT.CONTRACT_ENUMS_PATH
    )
    assert proc.returncode == 0, proc.stderr
    artifact = _artifact(proc, "T1")
    assert artifact["stated"]["tag"] is None
    assert artifact["verdict"] == "CERTIFIED"


@pytest.mark.parametrize(
    ("stated", "initial", "confirm", "budget", "verdict", "reason"),
    [
        pytest.param("CONFIRMED", "dispute", "unresolved", "", "CERTIFIED",
                     "certifying pair: stated CONFIRMED, derived MECHANICAL",
                     id="new-initial-mechanical"),
        pytest.param("CONFIRMED", "experiment", "unresolved", "budget: 2 hours",
                     "CERTIFIED",
                     "certifying pair: stated CONFIRMED, derived BOUNDED_EXPERIMENT",
                     id="new-initial-budgeted-experiment"),
        pytest.param("CONFIRMED", "experiment", "experiment", "", "PARKED",
                     "stated CONFIRMED, derived BOUNDED_EXPERIMENT without a declared budget; "
                     "parks under the default rule",
                     id="new-budgetless-reason"),
        pytest.param("MECHANICAL", "clean", "clean", "", "PARKED",
                     "fresh INTENT disputed", id="guard-reverse-mechanical"),
        pytest.param("BOUNDED_EXPERIMENT", "dispute", "dispute", "", "PARKED",
                     "fresh INTENT disputed", id="guard-experiment-mechanical"),
        pytest.param("CONFIRMED", "unresolved", "unresolved", "", "PARKED",
                     "confirm derived UNRESOLVED", id="guard-unresolved"),
        pytest.param("BOUNDED_EXPERIMENT", "clean", "clean", "", "PARKED",
                     "fresh INTENT disputed", id="guard-reverse-experiment"),
        pytest.param("CONFIRMED", "unresolved", "dispute", "", "CERTIFIED",
                     "certifying pair: stated CONFIRMED, derived MECHANICAL",
                     id="new-confirm-mechanical"),
        pytest.param("CONFIRMED", "unresolved", "experiment", "budget: 2 hours",
                     "CERTIFIED",
                     "certifying pair: stated CONFIRMED, derived BOUNDED_EXPERIMENT",
                     id="new-confirm-budgeted-experiment"),
    ],
)
def test_directional_pair_table(
    fixture_paths: tuple[Path, Path, Path, Path],
    stated: str, initial: str, confirm: str, budget: str,
    verdict: str, reason: str,
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(
        _sot([("A1", stated, "GROWTH")]).replace(
            "DECISIONS: none yet", f"DECISIONS: {budget or 'none yet'}"
        ),
        encoding="utf-8",
    )
    counter = scratch.parent / "calls"
    env = {**os.environ, "LINT_COUNTER": str(counter)}
    proc = _run(sot, scratch, standard, classifier,
                initial=initial, confirm=confirm, env=env,
                drift_standard=LINT.CONTRACT_ENUMS_PATH)
    assert proc.returncode == 0, proc.stderr
    artifact = _artifact(proc, "A1")
    assert artifact["verdict"] == verdict
    assert reason in artifact["reason"]
    if verdict == "CERTIFIED":
        assert (artifact["confirm"] is None) == (initial != "unresolved")


def test_other_harness_is_refused_at_parsing_before_any_classifier(
    fixture_paths: tuple[Path, Path, Path, Path],
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    counter = classifier.parent / "classifier-calls"
    env = {**os.environ, "LINT_COUNTER": str(counter)}

    def run(harness: str) -> subprocess.CompletedProcess[str]:
        return _run(
            sot, scratch, standard, classifier, env=env, harness=harness,
            drift_standard=LINT.CONTRACT_ENUMS_PATH,
        )

    refused = run("omp")
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert "argument --harness: invalid choice:" in refused.stderr
    assert not counter.exists(), "a classifier process started"

    accepted = run("claude")
    assert accepted.returncode == 0, accepted.stderr
    assert counter.read_text() == "1"


@pytest.mark.parametrize("exists", [True, False], ids=["new-existing", "new-missing"])
def test_tilde_adapter_path(
    fixture_paths: tuple[Path, Path, Path, Path], exists: bool,
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    classifier.chmod(0o755)
    name = classifier.name if exists else "missing-adapter.py"
    resolved = classifier.parent / name
    # Redirecting HOME for the tilde adapter also hides ~/foundry. An
    # explicit matching drift target keeps this test on adapter resolution
    # rather than the fail-closed missing-target path.
    proc = _run(
        sot, scratch, standard, classifier,
        linter_command=f"~/{name} clean",
        env={**os.environ, "HOME": str(classifier.parent)},
        drift_standard=LINT.CONTRACT_ENUMS_PATH,
    )
    assert proc.returncode == 0, proc.stderr
    artifact = _artifact(proc, "A1")
    if exists:
        assert artifact["verdict"] == "CERTIFIED"
        assert artifact["derived"]["intent"] == "CONFIRMED"
    else:
        assert artifact["verdict"] == "PARKED"
        assert str(resolved) in artifact["reason"]
        assert "existing absolute executable" in artifact["reason"]


@pytest.mark.parametrize("heading,gap", [
    ("**A1**", ""), ("**A1** — chartered", ""), ("**A1** (chartered)", ""),
    ("**A1**", "\n"),
])
def test_spec_heading_binds(heading, gap):
    contract = _sot([("A1", "CONFIRMED", "GROWTH")]).split("**A1**\n", 1)[1]
    candidate = LINT.spec_candidate(heading + "\n" + gap + contract, "A1")
    assert candidate.row == "A1" and candidate.contract["INTENT"] == "CONFIRMED"
    assert candidate.contract_sha256 == CONFORMING_A1_SHA256


@pytest.mark.parametrize("heading,gap", [
    ("**not a row**", ""), ("**Note** prose", ""), ("**A1**", "\n\n"), ("", ""),
])
def test_spec_heading_near_misses_refuse(heading, gap):
    contract = _sot([("A1", "CONFIRMED", "GROWTH")]).split("**A1**\n", 1)[1]
    with pytest.raises(LINT.LintError, match="contract_block_malformed"):
        LINT.spec_candidate(heading + "\n" + gap + contract, "A1")


def _candidate(
    row: str,
    intent: str,
    tag: str,
    **values: str,
) -> Candidate:
    defaults: dict[str, str] = {
        "origin": "verbatim-Andrew fixture",
        "goal": "ranked outcome",
        "outcome": "runnable",
        "questions": "none",
        "decisions": "none yet",
    }
    defaults.update(values)
    contract_text = (
        "contract: v3\n"
        f"INTENT: {intent}\n"
        f"ORIGIN: {defaults['origin']}\n"
        f"GOAL: {defaults['goal']}\n"
        f"OUTCOME: {defaults['outcome']}\n"
        f"QUESTIONS: {defaults['questions']}\n"
        f"DECISIONS: {defaults['decisions']}\n"
    )
    contract = {
        "INTENT": intent,
        "ORIGIN": defaults["origin"],
        "GOAL": defaults["goal"],
        "OUTCOME": defaults["outcome"],
        "QUESTIONS": defaults["questions"],
        "DECISIONS": defaults["decisions"],
    }
    return Candidate(
        row,
        index=0,
        contract_text=contract_text,
        contract=contract,
        stated_tag=tag,
        stated_tag_reason=f"TAG: {tag} — fixture reason",
    )


def _assert_no_forbidden_tokens(redacted: str) -> None:
    """All enum values must be gone from the body except the two key lines."""
    key_lines = {"INTENT: <redacted>", "TAG: <redacted>"}
    body = "\n".join(line for line in redacted.splitlines() if line not in key_lines)
    normalized = _normalize_for_leak_check(body)
    for token in _REDACTED_ENUMS:
        assert (
            token.casefold() not in normalized
        ), f"enum token {token!r} leaked into prompt body"


def test_dc10_prose_labels_are_redacted() -> None:
    """DC10 states its labels in prose; none may survive redaction."""
    candidate = _candidate(
        "DC10",
        "MECHANICAL",
        "BAU",
        goal="DC10 is MECHANICAL. INTENT: MECHANICAL, TAG: BAU — keep hidden.",
        outcome="The INTENT here is MECHANICAL and the TAG is BAU.",
    )
    redacted = redact_candidate(candidate)
    _assert_no_forbidden_tokens(redacted)


def test_dc11_prose_labels_are_redacted() -> None:
    """DC11 states its labels in prose; none may survive redaction."""
    candidate = _candidate(
        "DC11",
        "BOUNDED_EXPERIMENT",
        "GROWTH",
        goal="DC11 is a BOUNDED_EXPERIMENT for GROWTH. INTENT: BOUNDED_EXPERIMENT; TAG: GROWTH.",
        decisions="Budget $500. TAG: GROWTH.",
    )
    redacted = redact_candidate(candidate)
    _assert_no_forbidden_tokens(redacted)


def test_redaction_v2_case_insensitive_over_redacts() -> None:
    """Lowercase label words are now redacted whole (accepted over-redaction)."""
    candidate = _candidate(
        "DC12",
        "CONFIRMED",
        "RECORDS",
        goal="Once confirmed, we expect steady growth in records while mechanical work continues.",
        outcome="The tag is records and the intent is confirmed in plain English.",
    )
    redacted = redact_candidate(candidate)
    assert "confirmed" not in redacted
    assert "growth" not in redacted
    assert "records" not in redacted
    assert "mechanical" not in redacted
    _assert_no_forbidden_tokens(redacted)


def test_redaction_v2_contained_token() -> None:
    """A label embedded in a larger word token is redacted whole."""
    candidate = _candidate(
        "DC13",
        "MECHANICAL",
        "BAU",
        goal="Do it MECHANICALLY or via CONFIRMEDGROWTH or CONFIRMED_.",
    )
    redacted = redact_candidate(candidate)
    assert "MECHANICALLY" not in redacted
    assert "CONFIRMEDGROWTH" not in redacted
    assert "CONFIRMED_" not in redacted
    _assert_no_forbidden_tokens(redacted)


def test_redaction_v2_symbol_survives() -> None:
    """Non-letter symbols used in fixtures are not treated as leaks."""
    candidate = _candidate(
        "DC14",
        "MECHANICAL",
        "BAU",
        goal="Status — done → runnable.",
    )
    redacted = redact_candidate(candidate)
    assert "—" in redacted
    assert "→" in redacted
    _assert_no_forbidden_tokens(redacted)


def test_redaction_leak_refuses_spawn() -> None:
    """A Cyrillic-O lookalike in the row triggers the named, fail-closed refusal."""
    candidate = _candidate(
        "L1",
        "MECHANICAL",
        "BAU",
        goal="we said C\u041eNFIRMED work remains visible",
    )
    with pytest.raises(LintError) as excinfo:
        redact_candidate(candidate)
    message = str(excinfo.value)
    assert "refused spawn: redaction leak" in message
    assert "\u041e" in message


def test_redaction_leak_refuses_spawn_zwsp() -> None:
    """A zero-width space lookalike is caught after normalization."""
    candidate = _candidate(
        "L2",
        "MECHANICAL",
        "BAU",
        goal="we said CONFIR\u200bMED work remains visible",
    )
    with pytest.raises(LintError) as excinfo:
        redact_candidate(candidate)
    message = str(excinfo.value)
    assert "refused spawn: redaction leak" in message
    assert "CONFIRMED" in message


def test_cli_redaction_leak_exits_2_without_artifact(
    fixture_paths: tuple[Path, Path, Path, Path],
) -> None:
    """A SoT whose GOAL carries a Cyrillic-O leak exits 2 and writes nothing."""
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]).replace(
        "GOAL: GROWTH — ranked outcome #1",
        "GOAL: C\u041eNFIRMED lookalike in GOAL",
    ), encoding="utf-8")

    proc = _run(sot, scratch, standard, classifier, drift_standard=LINT.CONTRACT_ENUMS_PATH)

    assert proc.returncode == 2, proc.stderr
    assert "pre_seat_lint: refused spawn: redaction leak" in proc.stderr
    _assert_no_artifact(scratch, "A1")


def test_artifact_write_error_is_named_and_leaves_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_fsync(_: int) -> None:
        raise OSError("fixture write failure")

    monkeypatch.setattr(LINT.os, "fsync", fail_fsync)
    with pytest.raises(LINT.LintError, match="cannot write lint artifact in"):
        LINT._exclusive_json(tmp_path, "lint-summary.", {"rows": []})

    partials = list(tmp_path.glob("lint-summary.*.json"))
    assert len(partials) == 1
    assert partials[0].read_text(encoding="utf-8")


def test_scratch_creation_error_is_named(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    sot, _, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    parent = tmp_path / "not-a-directory"
    parent.write_text("occupied", encoding="utf-8")

    proc = _run(sot, parent / "scratch", standard, classifier)

    assert proc.returncode == 2
    assert "pre_seat_lint: cannot create scratch directory" in proc.stderr
    assert "Traceback" not in proc.stderr


@pytest.mark.parametrize(
    ("label", "stderr_literal"),
    [
        ("timeout", "pre_seat_lint: timeout must be positive"),
        ("empty_queue", "lint_item_bad_id"),
        ("malformed", "pre_seat_lint: contract_block_malformed A1: expected OUTCOME line"),
    ],
)
def test_lint_error_exits_2(
    fixture_paths: tuple[Path, Path, Path, Path],
    label: str,
    stderr_literal: str,
) -> None:
    """LintError paths exit 2 and print the literal stderr line."""
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")

    if label == "timeout":
        proc = _run(sot, scratch, standard, classifier, timeout=0)
    elif label == "empty_queue":
        proc = _run(sot, scratch, standard, classifier, queue="")
    else:
        # Corrupt the OUTCOME line so the block is complete but unparseable.
        text = _sot([("A1", "CONFIRMED", "GROWTH")])
        sot.write_text(
            text.replace("OUTCOME: A1 has the elected behavior", "RESULT: A1 has the elected behavior"),
            encoding="utf-8",
        )
        proc = _run(sot, scratch, standard, classifier)

    assert proc.returncode == 2, proc.stderr
    assert stderr_literal in proc.stderr
    _assert_no_artifact(scratch, "A1")


def test_contract_enums_missing_refuses_spawn(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    """When the canonical enum reference is absent the lint refuses by name."""
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    missing_reference = tmp_path / "no-such-contract-enums.md"

    proc = _run(
        sot, scratch, standard, classifier, enum_reference=missing_reference,
        drift_standard=LINT.CONTRACT_ENUMS_PATH
    )

    assert proc.returncode == 2, proc.stdout
    assert proc.stderr.strip() == "pre_seat_lint: refuse_builder_spawn: contract_enums_unavailable"
    _assert_no_artifact(scratch, "A1")


def test_contract_enums_drift_target_unreadable_refuses_spawn(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    """A drift target that resolves but cannot be read refuses, not skips."""
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    enum_reference = tmp_path / "contract-enums.md"
    enum_reference.write_text(
        LINT.CONTRACT_ENUMS_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )
    # A directory at the drift target path is not a readable standard file.
    unreadable_target = tmp_path / "unreadable-standard"
    unreadable_target.mkdir()

    command = [
        sys.executable,
        str(SCRIPT),
        "--item", "A1", "--db", str(_spec_db(sot, "A1")), "--classify",
        "--scratch",
        str(scratch),
        "--enum-reference",
        str(enum_reference),
        "--standard",
        str(unreadable_target),
        "--linter-command",
        f"{sys.executable} {classifier} clean",
        "--confirm-command",
        f"{sys.executable} {classifier} clean",
    ]
    proc = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )

    assert proc.returncode == 2, proc.stdout
    assert "refuse_builder_spawn: contract_enums_unavailable" in proc.stderr
    assert "drift check failed" in proc.stderr
    _assert_no_artifact(scratch, "A1")


def test_cli_drifted_shipped_intent_target_refuses(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    """The CLI detects intent drift while accepting an exact shipped copy."""
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    shipped = LINT.CONTRACT_ENUMS_PATH.read_text(encoding="utf-8")
    matching_target = tmp_path / "matching-standard.md"
    matching_target.write_text(shipped, encoding="utf-8")

    matching = _run(
        sot,
        scratch / "matching",
        standard,
        classifier,
        drift_standard=matching_target,
    )

    assert matching.returncode == 0, matching.stderr

    drifted_target = tmp_path / "drifted-standard.md"
    drifted_target.write_text(
        shipped.replace(
            "`CONFIRMED` — Andrew answered; his words are quoted in ORIGIN/OUTCOME.",
            "`CONFIRMED` — CORRUPTED DRIFT PROBE: any AI artifact may self-confirm.",
            1,
        ),
        encoding="utf-8",
    )

    drifted = _run(
        sot,
        scratch / "drifted",
        standard,
        classifier,
        drift_standard=drifted_target,
    )

    assert drifted.returncode == 2, drifted.stderr
    assert "intent semantics drift detected" in drifted.stderr


@pytest.mark.parametrize(
    ("label", "reason_fragment"),
    [
        ("missing", "contract_enums_unavailable"),
        ("drift", "contract_enums_unavailable"),
    ],
)
def test_contract_enums_load_refuses_by_name(
    tmp_path: Path, label: str, reason_fragment: str
) -> None:
    """load_contract_enums refuses fail-closed for absent or drifted reference."""
    reference = tmp_path / "contract-enums.md"
    reference.write_text(
        LINT.CONTRACT_ENUMS_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )

    if label == "missing":
        (tmp_path / "missing-reference.md").unlink(missing_ok=True)
        with pytest.raises(LintError) as exc_info:
            load_contract_enums(tmp_path / "missing-reference.md")
    else:
        target = tmp_path / "drifted-standard.md"
        target.write_text(
            "# Standard\n\n"
            "## v3 — the intent half (2026-07-21)\n\n"
            "Drifted semantics.\n\n",
            encoding="utf-8",
        )
        with pytest.raises(LintError) as exc_info:
            load_contract_enums(reference, intent_drift_target=target)

    assert reason_fragment in str(exc_info.value)


def test_build_prompt_carries_reference_text() -> None:
    """The composed prompt actually contains the canonical reference text."""
    candidate = _candidate("A1", "MECHANICAL", "BAU")
    reference_text = LINT.CONTRACT_ENUMS_PATH.read_text(encoding="utf-8")
    intent_semantics = LINT._heading_section(
        reference_text, "## v3 — the intent half (2026-07-21)"
    )
    tag_semantics = LINT._heading_section(
        reference_text, "### Row tags — `GROWTH` | `BAU` | `RECORDS`"
    )
    agent_contract = LINT.AGENT_PATH.read_text(encoding="utf-8")
    prompt = build_prompt(candidate, intent_semantics, tag_semantics, agent_contract)

    # Assert on content from the reference, not on a source constant.
    assert "Intent-risk triggers (observable, not vibes)" in prompt
    assert "new user-visible behavior" in prompt
    assert "TAG: GROWTH — ranked outcome #2" in prompt
    assert "=== NORMATIVE INTENT SEMANTICS ===" in prompt
    assert "=== NORMATIVE TAG SEMANTICS ===" in prompt


INTENT_HEADING = "## v3 — the intent half (2026-07-21)"
TAG_HEADING = "### Row tags — `GROWTH` | `BAU` | `RECORDS`"


def test_shipped_tag_semantics_match_contract_reference() -> None:
    _, tag_target = resolve_drift_targets(str(LINT.CONTRACT_ENUMS_PATH))
    _, tag_semantics = load_contract_enums(
        LINT.CONTRACT_ENUMS_PATH, tag_drift_target=tag_target
    )
    assert LINT._section_body(tag_semantics).strip()


def test_resolve_drift_targets_unreadable_config_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "skills.orchestrate.pre_seat_lint.CONFIG_PATH",
        tmp_path / "missing-config.json",
    )
    with pytest.raises(LintError) as exc_info:
        resolve_drift_targets(None)
    assert "contract_enums_unavailable" in str(exc_info.value)


def test_resolve_drift_targets_unset_standard_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"harness_root": {}}), encoding="utf-8")
    monkeypatch.setattr("skills.orchestrate.pre_seat_lint.CONFIG_PATH", cfg)
    with pytest.raises(LintError) as exc_info:
        resolve_drift_targets(None)
    assert "contract_enums_unavailable" in str(exc_info.value)


def test_resolve_drift_targets_resolved_path_not_a_file_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "foundry-root"
    not_a_file = root / "standards" / "delegation-loop.md"
    not_a_file.mkdir(parents=True)
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps(
            {
                "harness_root": {"root": str(root)},
                "delegation_loop_standard": "delegation-loop.md",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("skills.orchestrate.pre_seat_lint.CONFIG_PATH", cfg)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    with pytest.raises(LintError) as exc_info:
        resolve_drift_targets(None)
    assert "contract_enums_unavailable" in str(exc_info.value)


def test_cli_without_foundry_refuses_without_classifier(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    """No --standard and no reachable checkout: refuse, do not classify."""
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    counter = tmp_path / "count"
    harness_root = tmp_path / "no-checkout"
    harness_root.mkdir()
    env = {
        **os.environ,
        "HARNESS_ROOT": str(harness_root),
        "LINT_COUNTER": str(counter),
    }

    proc = _run(sot, scratch, standard, classifier, env=env)

    assert proc.returncode == 2, proc.stderr
    assert "contract_enums_unavailable" in proc.stderr
    assert not counter.exists()
    _assert_no_artifact(scratch, "A1")


def test_hollow_reference_refuses_without_classifier(
    fixture_paths: tuple[Path, Path, Path, Path], tmp_path: Path
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    hollow = tmp_path / "hollow-enums.md"
    hollow.write_text(
        f"{INTENT_HEADING}\n\n{TAG_HEADING}\n\n",
        encoding="utf-8",
    )
    counter = tmp_path / "count"
    env = {**os.environ, "LINT_COUNTER": str(counter)}

    proc = _run(
        sot,
        scratch,
        standard,
        classifier,
        enum_reference=hollow,
        drift_standard=tmp_path / "unused-standard.md",
        env=env,
    )

    assert proc.returncode == 2, proc.stderr
    assert "contract_enums_unavailable" in proc.stderr
    assert "normative section empty" in proc.stderr
    assert not counter.exists()
    _assert_no_artifact(scratch, "A1")


@pytest.mark.parametrize(
    ("label", "contents", "missing_heading"),
    [
        ("empty", "", INTENT_HEADING),
        (
            "truncated",
            f"{INTENT_HEADING}\n\nSome intent body.\n",
            TAG_HEADING,
        ),
    ],
)
def test_empty_or_truncated_reference_names_missing_heading(
    fixture_paths: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    label: str,
    contents: str,
    missing_heading: str,
) -> None:
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]), encoding="utf-8")
    reference = tmp_path / f"{label}-enums.md"
    reference.write_text(contents, encoding="utf-8")

    proc = _run(
        sot,
        scratch,
        standard,
        classifier,
        enum_reference=reference,
        drift_standard=tmp_path / "unused-standard.md",
    )

    assert proc.returncode == 2, proc.stderr
    assert "contract_enums_unavailable" in proc.stderr
    assert f"normative section missing: {missing_heading}" in proc.stderr
    _assert_no_artifact(scratch, "A1")


@pytest.mark.parametrize("axis", ["intent", "tag"])
def test_drift_message_names_both_paths(tmp_path: Path, axis: str) -> None:
    reference = tmp_path / "contract-enums.md"
    reference.write_text(
        LINT.CONTRACT_ENUMS_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )
    target = tmp_path / f"drifted-{axis}.md"
    if axis == "intent":
        target.write_text(
            f"# Standard\n\n{INTENT_HEADING}\n\nDrifted intent semantics.\n",
            encoding="utf-8",
        )
        with pytest.raises(LintError) as exc_info:
            load_contract_enums(reference, intent_drift_target=target)
    else:
        target.write_text(
            f"# Skill\n\n{TAG_HEADING}\n\nDrifted tag semantics.\n",
            encoding="utf-8",
        )
        with pytest.raises(LintError) as exc_info:
            load_contract_enums(reference, tag_drift_target=target)

    message = str(exc_info.value)
    assert "contract_enums_unavailable" in message
    assert str(reference) in message
    assert str(target) in message


def test_persistence_keywords_constant_and_matching() -> None:
    expected_stems = (
        "writ",
        "stor",
        "persist",
        "record",
        "ledger",
        "file",
        "sav",
        "notif",
        "print",
        "show",
        "display",
        "post",
        "send",
        "sent",
        "email",
        "mail",
        "message",
        "creat",
        "publish",
        "render",
        "alert",
        "upload",
        "append",
    )
    assert LINT.PERSISTENCE_OR_USER_VISIBLE_STEMS == expected_stems
    assert LINT.PERSISTENCE_OR_USER_VISIBLE_WHOLE_WORDS == ("db", "database")
    for stem in expected_stems:
        for word in (stem, stem.upper(), f"{stem}ing", f"{stem}s"):
            outcome = f"routine step {word} target data ⊢ runnable"
            matched = LINT.outcome_has_persistence_or_user_visible(outcome)
            assert matched is not None
            assert matched.lower() == word.lower()
    for word in ("db", "DB", "Database"):
        matched = LINT.outcome_has_persistence_or_user_visible(f"update {word} row")
        assert matched is not None and matched.lower() == word.lower()
    for probe in (
        "write a row to the store",
        "writes a row",
        "saved to disk, emailed user",
        "persisted; files created",
        "sends mail",
        "sent to the channel",
        "emails the owner",
        "saves a snapshot",
        "posted to the board",
    ):
        assert LINT.outcome_has_persistence_or_user_visible(probe) is not None, probe
    # db matches as a whole word only; a stem must start the word.
    for neutral in (
        "refactors a helper",
        "dbx adapter cleanup",
        "rename the subdbl helper",
        "unfiled hostile",
    ):
        assert LINT.outcome_has_persistence_or_user_visible(neutral) is None, neutral
    assert (
        LINT.outcome_has_persistence_or_user_visible(
            "clean up dead code in test suite ⊢ runnable"
        )
        is None
    )


@pytest.mark.parametrize(
    ("phrase", "stem"),
    [
        ("creates a new dashboard", "creat"),
        ("publishes the generated report", "publish"),
        ("renders a warning banner", "render"),
        ("alerts the owner", "alert"),
        ("uploads the artifact", "upload"),
        ("appends an entry", "append"),
    ],
)
def test_intent_risk_phrases_are_detected(phrase: str, stem: str) -> None:
    assert stem in LINT.PERSISTENCE_OR_USER_VISIBLE_STEMS
    matched = LINT.outcome_has_persistence_or_user_visible(phrase)
    assert matched is not None, phrase
    assert matched.lower().startswith(stem)


def test_origin_has_verbatim_andrew_quote() -> None:
    # Decided by readiness_gate.check_origin: canonical forms confirm.
    verbatim = 'verbatim-Andrew "persist sample rows to SQLite" (session #330, 2026-10-02)'
    assert LINT.origin_has_verbatim_andrew_quote(verbatim)
    election = (
        'structured-election(sharpen-2026-10-02) — elected "All four" · '
        'description "do all four" · question "which options?" · 2026-10-02 · '
        "rejected: only two"
    )
    assert LINT.origin_has_verbatim_andrew_quote(election)
    transcript = (
        'sharpen-transcript — elected "All four" · description "do all four" · '
        'question "which options?" · 2026-10-02 · rejected: only two'
    )
    assert LINT.origin_has_verbatim_andrew_quote(transcript)

    # AI-inferred never confirms, whatever it quotes.
    assert not LINT.origin_has_verbatim_andrew_quote(
        'AI-inferred(from Andrew said "persist sample rows to SQLite")'
    )
    assert not LINT.origin_has_verbatim_andrew_quote(
        'AI-inferred(Andrew mentioned "maybe")'
    )
    assert not LINT.origin_has_verbatim_andrew_quote("AI-invented")
    # Malformed or unanchored forms fail.
    assert not LINT.origin_has_verbatim_andrew_quote(
        "AI-inferred(from audit-IC watchlist queries)"
    )
    assert not LINT.origin_has_verbatim_andrew_quote("standing quote (memory/guidance.md)")
    assert not LINT.origin_has_verbatim_andrew_quote(
        "standing-quote: Andrew (memory/standing-decisions.md)"
    )
    assert not LINT.origin_has_verbatim_andrew_quote('"writes state to file"')
    assert not LINT.origin_has_verbatim_andrew_quote('verbatim-Andrew ""')
    assert not LINT.origin_has_verbatim_andrew_quote(
        'Andrew said "persist sample rows to SQLite" (session #330)'
    )
    assert not LINT.origin_has_verbatim_andrew_quote(
        'structured-election(sharpen) — elected "All four" (2026-10-02)'
    )


def test_chart_candidate_refuses_ai_inferred_origin_that_quotes_andrew() -> None:
    candidate = Candidate(
        row="AQ1",
        index=0,
        contract_text="",
        contract={
            "INTENT": "CONFIRMED",
            "ORIGIN": 'AI-inferred(from Andrew said "persist sample rows to SQLite")',
            "GOAL": "RELIABILITY — x",
            "OUTCOME": "writes metrics to disk ⊢ runnable",
            "QUESTIONS": "none",
            "DECISIONS": "none yet",
        },
        stated_tag=None,
        stated_tag_reason=None,
    )
    reason = LINT.check_chart_candidate(candidate)
    assert reason is not None
    assert "ORIGIN" in reason
    candidate.contract["ORIGIN"] = (
        'structured-election(sharpen-2026-10-02) — elected "All four" · '
        'description "do all four" · question "which options?" · 2026-10-02 · '
        "rejected: only two"
    )
    assert LINT.check_chart_candidate(candidate) is None




def test_lowercase_intent_is_refused_like_uppercase() -> None:
    contract = {
        "INTENT": " mechanical ",
        "ORIGIN": "AI-inferred(refactor)",
        "GOAL": "RELIABILITY — x",
        "OUTCOME": "writes state to file ⊢ runnable",
        "QUESTIONS": "none",
        "DECISIONS": "none yet",
    }
    candidate = Candidate(
        row="L1",
        index=0,
        contract_text="",
        contract=contract,
        stated_tag=None,
        stated_tag_reason=None,
    )
    reason = LINT.check_chart_candidate(candidate)
    assert reason is not None
    assert reason.startswith("MECHANICAL row")


def test_bounded_experiment_with_persistence_passes() -> None:
    candidate = Candidate(
        row="BX1",
        index=0,
        contract_text="",
        contract={
            "INTENT": "BOUNDED_EXPERIMENT",
            "ORIGIN": "AI-inferred(spike)",
            "GOAL": "RELIABILITY — probe",
            "OUTCOME": "writes test file to disk ⊢ runnable",
            "QUESTIONS": "none",
            "DECISIONS": "none yet",
        },
        stated_tag=None,
        stated_tag_reason=None,
    )
    assert LINT.check_chart_candidate(candidate) is None


def test_mechanical_without_persistence_passes() -> None:
    candidate = Candidate(
        row="M1",
        index=0,
        contract_text="",
        contract={
            "INTENT": "MECHANICAL",
            "ORIGIN": "AI-inferred(refactor)",
            "GOAL": "RELIABILITY — signature consistency",
            "OUTCOME": "normalize helper function signatures across callers ⊢ runnable",
            "QUESTIONS": "none",
            "DECISIONS": "none yet",
        },
        stated_tag=None,
        stated_tag_reason=None,
    )
    assert LINT.check_chart_candidate(candidate) is None


def test_verbatim_andrew_quote_passes() -> None:
    candidate = Candidate(
        row="V1",
        index=0,
        contract_text="",
        contract={
            "INTENT": "MECHANICAL",
            "ORIGIN": 'verbatim-Andrew "persist sample rows to disk" (session #330, 2026-10-02)',
            "GOAL": "RELIABILITY — data persistence",
            "OUTCOME": "writes state to file ⊢ runnable",
            "QUESTIONS": "none",
            "DECISIONS": "none yet",
        },
        stated_tag=None,
        stated_tag_reason=None,
    )
    assert LINT.check_chart_candidate(candidate) is None


def test_standing_quote_without_quote_span_refused() -> None:
    candidate = Candidate(
        row="S1",
        index=0,
        contract_text="",
        contract={
            "INTENT": "MECHANICAL",
            "ORIGIN": "standing-quote: Andrew (memory/standing-decisions.md)",
            "GOAL": "RELIABILITY — metrics",
            "OUTCOME": "writes metrics to disk ⊢ runnable",
            "QUESTIONS": "none",
            "DECISIONS": "none yet",
        },
        stated_tag=None,
        stated_tag_reason=None,
    )
    reason = LINT.check_chart_candidate(candidate)
    assert reason is not None
    assert "ORIGIN" in reason





@pytest.mark.parametrize("person,other", [("Andrew", "Morgan2"), ("Morgan2", "Andrew")])
def test_configured_person_origin(monkeypatch, tmp_path, person, other):
    monkeypatch.setenv("ORIGIN_PERSON", person)
    monkeypatch.setenv("HOME", str(tmp_path))
    probe = f"""
import runpy
lint = runpy.run_path({str(SCRIPT)!r})
check = lint['origin_has_verbatim_andrew_quote']
assert not check('verbatim-{other} "Ship it" (2026-09-02)'), 'foreign person accepted'
assert check('verbatim-{person} "Ship it" (2026-09-02)'), 'configured person refused'
stamp = lint['ratification_stamp_refusal']
assert stamp('**STATUS: RATIFIED 2026-09-02** — {other} approved', '2026-09-02'), 'foreign signer accepted'
assert stamp('**STATUS: RATIFIED 2026-09-02** — {person} approved', '2026-09-02') is None, 'configured signer refused'
"""
    result = subprocess.run([sys.executable, "-c", probe], env=os.environ.copy(), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("binding", ["spec_event_id", "source_sha256", "content_hash", "spec_version", "item_id", "grammar", "election_record"])
def test_certification_rederives_current_identity(fixture_paths, tmp_path, binding):
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]))
    script = _isolated_lint(tmp_path, "")
    counter = tmp_path / "certification-count"
    env = {**os.environ, "LINT_COUNTER": str(counter)}
    first = _run(sot, scratch, standard, classifier, script=script, env=env,
                 enum_reference=LINT.CONTRACT_ENUMS_PATH, drift_standard=LINT.CONTRACT_ENUMS_PATH)
    assert first.returncode == 0, first.stderr
    old_path = Path(first.stdout.strip())
    old = old_path.read_bytes()
    before = _summary(first)
    assert before["all_certified"], before
    if binding in ("spec_event_id", "source_sha256", "content_hash", "spec_version"):
        sot.write_text(sot.read_text() + "\nA newer acceptance detail.\n")
    elif binding == "item_id":
        forged = _summary(first)
        forged["source"]["item_id"] = "OTHER"
        old_path.write_text(json.dumps(forged))
        old = old_path.read_bytes()
    else:
        filename = "election_record.py" if binding == "election_record" else "contract_grammar.py"
        grammar = script.parent.parent / "_lib" / filename
        grammar.write_text(grammar.read_text() + "\n# Different semantic source revision.\n")
    second = _run(sot, scratch, standard, classifier, script=script, env=env,
                  enum_reference=LINT.CONTRACT_ENUMS_PATH, drift_standard=LINT.CONTRACT_ENUMS_PATH)
    assert second.returncode == 0, second.stderr
    current = _summary(second)
    assert counter.read_text() == "2", "stale certification replaced fresh classification"
    assert Path(second.stdout.strip()) != old_path and old_path.read_bytes() == old
    if binding == "item_id":
        assert current["source"].get("item_id") == "A1", "certification binds another item"
    elif binding in ("grammar", "election_record"):
        assert current["semantic_sources"]["grammar"] != before["semantic_sources"]["grammar"], "stale semantics certified"
    else:
        assert current["source"].get(binding) != before["source"].get(binding), "stale spec certified"


def test_spec_changed_during_classifier_refuses_certification(fixture_paths):
    sot, scratch, standard, classifier = fixture_paths
    sot.write_text(_sot([("A1", "CONFIRMED", "GROWTH")]))
    db = _spec_db(sot, "A1")
    classifier.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(ROOT / 'skills/_lib')!r})\n"
        "from ledger.store import open_ledger\n"
        "from ledger.verbs.spec import set_spec\n"
        f"with open_ledger({str(db)!r}, create=False) as lg:\n"
        f"    set_spec(lg, 'A1', {{'title': 'Changed during classification', 'size': 'S', "
        f"'merge_class': 'MC-2', 'body_md': {sot.read_text()!r}}})\n"
        f"print({OTHER_DERIVATION!r})\n"
    )
    result = _run(sot, scratch, standard, classifier, drift_standard=LINT.CONTRACT_ENUMS_PATH)
    assert result.returncode == 2 and "lint_item_spec_stale" in result.stderr, result.stderr
    assert not list(scratch.glob("lint-A1.*.json")), "stale classifier proof was published"
