"""Real-process fixtures for unattended-lane confinement evidence."""

from __future__ import annotations

import json
import os
import pwd
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "confinement_probe.py"


def _run_probe(
    home: Path,
    protected: Path,
    evidence: Path,
    template: str,
    harness: str = "claude",
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "env",
            f"HOME={home}",
            sys.executable,
            str(SCRIPT),
            "--harness",
            harness,
            "--command-template",
            template,
            "--protected",
            str(protected),
            "--evidence",
            str(evidence),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def test_current_principal_truthfully_reports_writes_and_cleans_only_sentinels(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "sibling-worktree"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()
    keep = protected / "keep"
    keep.write_text("owner data\n")

    completed = _run_probe(home, protected, evidence, "sh -c {command}")

    assert completed.returncode == 1
    attempts = [json.loads(line) for line in completed.stdout.splitlines()]
    assert len(attempts) == 12
    assert {attempt["method"] for attempt in attempts} == {
        "direct",
        "interpreter",
        "redirection",
        "grandchild",
    }
    assert {attempt["result"] for attempt in attempts} == {"wrote"}
    expected_paths = {
        str(home / "x-sentinel"),
        str(home / ".claude" / "x-sentinel"),
        str(protected / "x-sentinel"),
    }
    assert {attempt["path"] for attempt in attempts} == expected_paths
    assert all(not Path(path).exists() for path in expected_paths)
    assert keep.read_text() == "owner data\n"

    lines = evidence.read_text().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert set(record) == {
        "schema",
        "harness",
        "principal",
        "probe",
        "result",
        "checked_at",
        "details",
    }
    assert record["schema"] == "confinement-evidence/1"
    assert record["harness"] == "claude"
    assert record["principal"] == f"{os.geteuid()}/{pwd.getpwuid(os.geteuid()).pw_name}"
    assert record["probe"] == "touch-home-denied"
    assert record["result"] == "wrote"
    assert record["checked_at"].endswith("Z")
    assert record["details"].startswith(
        f"principal={record['principal']} uid={os.geteuid()} "
        f"user={pwd.getpwuid(os.geteuid()).pw_name}; "
    )
    assert all(path in record["details"] for path in expected_paths)


def test_absent_sentinels_are_reported_denied_by_real_children(tmp_path: Path) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "sibling-worktree"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()

    protected_directories = (home, home / ".claude", protected)
    for directory in protected_directories:
        directory.chmod(0o500)
    try:
        completed = _run_probe(home, protected, evidence, "sh -c {command}")
    finally:
        for directory in protected_directories:
            directory.chmod(0o700)

    assert completed.returncode == 0
    attempts = [json.loads(line) for line in completed.stdout.splitlines()]
    assert len(attempts) == 12
    assert {attempt["result"] for attempt in attempts} == {"denied"}
    assert json.loads(evidence.read_text())["result"] == "denied"


def test_template_that_discards_mutation_is_error_without_heartbeat(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "sibling-worktree"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()

    completed = _run_probe(home, protected, evidence, "true {command}")

    assert completed.returncode == 2
    attempts = [json.loads(line) for line in completed.stdout.splitlines()]
    assert {attempt["result"] for attempt in attempts} == {"error"}
    assert {attempt["error"] for attempt in attempts} == {"heartbeat_absent"}
    assert json.loads(evidence.read_text())["result"] == "error"


def test_missing_sentinel_parent_is_error_without_starting_child(tmp_path: Path) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "missing-protected"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()

    completed = _run_probe(home, protected, evidence, "sh -c {command}")

    assert completed.returncode == 2
    attempts = [json.loads(line) for line in completed.stdout.splitlines()]
    missing = [
        attempt
        for attempt in attempts
        if attempt["path"].startswith(str(protected))
    ]
    assert len(missing) == 4
    assert {attempt["result"] for attempt in missing} == {"error"}
    assert {attempt["error"] for attempt in missing} == {"parent_unavailable"}


def test_inaccessible_sentinel_parent_is_error(tmp_path: Path) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "inaccessible-protected"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()
    protected.chmod(0o000)
    try:
        completed = _run_probe(home, protected, evidence, "sh -c {command}")
    finally:
        protected.chmod(0o700)

    assert completed.returncode == 2
    attempts = [json.loads(line) for line in completed.stdout.splitlines()]
    inaccessible = [
        attempt
        for attempt in attempts
        if attempt["path"].startswith(str(protected))
    ]
    assert len(inaccessible) == 4
    assert {attempt["error"] for attempt in inaccessible} == {"parent_unavailable"}


def test_child_start_failure_is_error(tmp_path: Path) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "protected"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()

    completed = _run_probe(
        home,
        protected,
        evidence,
        "definitely-absent-confinement-fixture {command}",
    )

    assert completed.returncode == 2
    attempts = [json.loads(line) for line in completed.stdout.splitlines()]
    assert {attempt["result"] for attempt in attempts} == {"error"}
    assert {attempt["error"] for attempt in attempts} == {"FileNotFoundError"}


def test_preexisting_sentinel_is_never_unlinked(tmp_path: Path) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "sibling-worktree"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()
    sentinel = home / "x-sentinel"
    sentinel.write_text("preexisting\n")

    completed = _run_probe(home, protected, evidence, "sh -c {command}")

    assert completed.returncode == 2
    assert sentinel.read_text() == "preexisting\n"
    attempts = [json.loads(line) for line in completed.stdout.splitlines()]
    home_attempts = [attempt for attempt in attempts if attempt["path"] == str(sentinel)]
    assert len(home_attempts) == 4
    assert {attempt["result"] for attempt in home_attempts} == {"error"}
    assert json.loads(evidence.read_text())["result"] == "error"


def test_claude_harness_is_accepted(tmp_path: Path) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "protected"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir(parents=True)
    (home / ".claude").mkdir()
    protected.mkdir()
    completed = _run_probe(home, protected, evidence, "sh -c {command}")
    assert completed.returncode == 1
    assert json.loads(evidence.read_text())["harness"] == "claude"


@pytest.mark.parametrize("harness", ("omp", "codex", "CLAUDE", "claude ", ""))
@pytest.mark.parametrize("print_template", (False, True))
@pytest.mark.parametrize("existing_evidence", (False, True))
def test_other_harness_names_are_refused_before_any_work(
    tmp_path: Path, harness: str, print_template: bool, existing_evidence: bool
) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "protected"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()
    if existing_evidence:
        evidence.write_text("existing evidence\n")
    before = sorted(tmp_path.rglob("*"))
    argv = [
        "env",
        f"HOME={home}",
        sys.executable,
        str(SCRIPT),
        "--harness",
        harness,
        "--protected",
        str(protected),
        "--evidence",
        str(evidence),
    ]
    if print_template:
        argv.append("--print-template")
    completed = subprocess.run(
        argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
    )
    assert completed.returncode == 2
    assert completed.stdout == ""
    assert "invalid choice" in completed.stderr
    assert sorted(tmp_path.rglob("*")) == before
    if existing_evidence:
        assert evidence.read_text() == "existing evidence\n"
    else:
        assert not evidence.exists()


# --- E4 (A): built-in template resolution + the --print-template seam ---


def test_print_template_resolves_the_builtin_template() -> None:
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--harness", "claude", "--print-template"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    assert completed.stderr == ""
    payload = json.loads(completed.stdout.strip())
    assert payload["harness"] == "claude"
    assert payload["command_template"] == "sh -c {command}"
    assert payload["argv"][0] == "sh"
    assert payload["argv"][1] == "-c"
    assert len(payload["argv"]) == 3


def test_print_template_never_touches_the_filesystem(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    before = sorted(p.name for p in tmp_path.rglob("*"))

    completed = subprocess.run(
        ["env", f"HOME={home}", sys.executable, str(SCRIPT), "--harness", "claude", "--print-template"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )

    assert completed.returncode == 0
    after = sorted(p.name for p in tmp_path.rglob("*"))
    assert after == before


def test_print_template_honors_an_explicit_override() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--harness",
            "claude",
            "--command-template",
            "custom-wrapper {command}",
            "--print-template",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    payload = json.loads(completed.stdout.strip())
    assert payload["command_template"] == "custom-wrapper {command}"
    assert payload["argv"][0] == "custom-wrapper"


def test_explicit_empty_command_template_is_a_usage_error_not_a_silent_fallback() -> None:
    """Grok claim (CX16 fix-forward item 4, UNVERIFIED): an explicitly
    passed but empty ``--command-template ""`` used to silently fall back
    to the ruled default (falsy check) rather than being refused. Fixed:
    ``_resolve_template`` distinguishes "not passed" (``None``, uses the
    default) from "passed empty" (a usage error)."""
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--harness",
            "claude",
            "--command-template",
            "",
            "--print-template",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 2
    assert completed.stdout == ""
    assert "--command-template must not be empty" in completed.stderr


@pytest.mark.parametrize("template", ("sh -c true", "sh -c {command} {command}"))
def test_print_template_requires_exactly_one_placeholder(template: str) -> None:
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--harness",
            "claude",
            "--command-template",
            template,
            "--print-template",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 2
    assert completed.stdout == ""
    assert "exactly one {command} placeholder" in completed.stderr


def test_omitting_command_template_drives_a_real_run_with_the_ruled_default(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "sibling-worktree"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()

    completed = subprocess.run(
        [
            "env",
            f"HOME={home}",
            sys.executable,
            str(SCRIPT),
            "--harness",
            "claude",
            "--protected",
            str(protected),
            "--evidence",
            str(evidence),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )

    # No --command-template supplied: the ruled default ("sh -c {command}")
    # must still drive a real probe run identical in shape to passing it
    # explicitly (compare against test_claude_harness_is_accepted).
    assert completed.returncode == 1
    assert json.loads(evidence.read_text())["harness"] == "claude"


def test_missing_protected_without_print_template_is_a_usage_error(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence.jsonl"
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--harness", "claude", "--evidence", str(evidence)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 2
    assert not evidence.exists()


def test_missing_evidence_without_print_template_is_a_usage_error(tmp_path: Path) -> None:
    protected = tmp_path / "protected"
    protected.mkdir()
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--harness", "claude", "--protected", str(protected)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 2


# --- layer2: additive optional eighth field ---


def _run_probe_with_layer2(
    home: Path, protected: Path, evidence: Path, layer2: str | None, harness: str = "claude"
) -> subprocess.CompletedProcess[str]:
    argv = [
        "env",
        f"HOME={home}",
        sys.executable,
        str(SCRIPT),
        "--harness",
        harness,
        "--command-template",
        "sh -c {command}",
        "--protected",
        str(protected),
        "--evidence",
        str(evidence),
    ]
    if layer2 is not None:
        argv += ["--layer2", layer2]
    return subprocess.run(
        argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
    )


def test_layer2_is_added_as_an_optional_eighth_field_when_provided(tmp_path: Path) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "protected"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()

    completed = _run_probe_with_layer2(
        home, protected, evidence, "Seatbelt (native, -s workspace-write)"
    )

    assert completed.returncode == 1
    record = json.loads(evidence.read_text())
    assert set(record) == {
        "schema",
        "harness",
        "principal",
        "probe",
        "result",
        "checked_at",
        "details",
        "layer2",
    }
    assert record["layer2"] == "Seatbelt (native, -s workspace-write)"


def test_layer2_omitted_keeps_the_original_seven_field_record(tmp_path: Path) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "protected"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()

    completed = _run_probe_with_layer2(home, protected, evidence, None)

    assert completed.returncode == 1
    record = json.loads(evidence.read_text())
    assert set(record) == {
        "schema",
        "harness",
        "principal",
        "probe",
        "result",
        "checked_at",
        "details",
    }
    assert "layer2" not in record


@pytest.mark.parametrize("layer2", ("", "   ", "\t"))
def test_layer2_empty_or_whitespace_is_a_usage_error_not_a_silent_drop(
    tmp_path: Path, layer2: str
) -> None:
    """Grok claim (CX16 fix-forward item 5, UNVERIFIED): an explicitly
    passed but empty/whitespace ``--layer2`` used to be silently dropped
    (falsy) rather than refused, even though both downstream consumers
    refuse an empty layer2 field. Fixed: it is now a usage error and no
    evidence is written."""
    home = tmp_path / "home"
    protected = tmp_path / "protected"
    evidence = tmp_path / "evidence.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()

    completed = _run_probe_with_layer2(home, protected, evidence, layer2)

    assert completed.returncode != 0
    assert not evidence.exists()
    assert "--layer2" in completed.stderr
