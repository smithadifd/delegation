"""Tests for sandbox_expected_failures.py — fixture baselines only.

The live suite (test-launch-seat.sh) is never an input here. Scoring tests
write fixture manifests and baselines under tmp_path; one loader test checks
that the checked-in manifest remains compatible. The scorer's contract is
SET EQUALITY in both directions — an extra observed failure fails, a stale
manifest entry fails — plus fail-closed behaviour for unknown suite ids and
malformed manifests.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "skills" / "orchestrate" / "sandbox_expected_failures.py"

sys.path.insert(0, str(SCRIPT.parent))

import sandbox_expected_failures as sef  # noqa: E402

SUITE = "fixture-suite"


def _suite(*labels: str) -> dict:
    return {
        "expected_failures": [
            {"label": label, "mechanism": "pid-liveness"} for label in labels
        ]
    }


def _manifest(tmp_path: Path, suites: dict) -> Path:
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"version": 1, "suites": suites}), encoding="utf-8")
    return path


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )


def test_exact_match_passes(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path, {SUITE: _suite("alpha fails", "beta fails")})
    completed = _run(
        SUITE, "--manifest", str(manifest),
        "--label", "alpha fails", "--label", "beta fails",
    )
    assert completed.returncode == 0
    assert completed.stderr == ""
    assert completed.stdout == (
        f"PASS: {SUITE} sandbox baseline equals the 2 expected failure(s)\n"
    )


def test_extra_failure_fails_naming_the_extra(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path, {SUITE: _suite("alpha fails", "beta fails")})
    completed = _run(
        SUITE, "--manifest", str(manifest),
        "--label", "alpha fails", "--label", "beta fails", "--label", "gamma fails",
    )
    assert completed.returncode == 1
    assert "unexpected_failures" in completed.stderr
    assert "gamma fails" in completed.stderr
    assert "stale" not in completed.stderr


def test_stale_manifest_entry_fails_naming_the_stale_entry(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path, {SUITE: _suite("alpha fails", "beta fails")})
    completed = _run(
        SUITE, "--manifest", str(manifest), "--label", "alpha fails"
    )
    assert completed.returncode == 1
    assert "stale_expected_failures" in completed.stderr
    assert "beta fails" in completed.stderr
    assert "unexpected" not in completed.stderr


def test_unknown_suite_id_fails_closed(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path, {SUITE: _suite("alpha fails")})
    completed = _run(
        "ghost-suite", "--manifest", str(manifest), "--label", "alpha fails"
    )
    assert completed.returncode == 1
    assert "suite_unknown (ghost-suite)" in completed.stderr
    with pytest.raises(sef.SuiteUnknown):
        sef.score_baseline("ghost-suite", ["alpha fails"], sef.load_manifest(manifest))


_MALFORMED_PAYLOADS = {
    "not_json": "not json at all {",
    "top_level_not_object": "[]",
    "no_suites_key": "{}",
    "unsupported_version": json.dumps({"version": 999, "suites": {}}),
    "missing_version": json.dumps({"suites": {}}),
    "boolean_version": json.dumps({"version": True, "suites": {}}),
    "expected_failures_not_a_list": json.dumps(
        {"version": 1, "suites": {SUITE: {"expected_failures": "notalist"}}}
    ),
    "entry_missing_label": json.dumps(
        {"version": 1, "suites": {SUITE: {"expected_failures": [{"mechanism": "pid-liveness"}]}}}
    ),
    "entry_empty_mechanism": json.dumps(
        {"version": 1, "suites": {SUITE: {"expected_failures": [{"label": "x", "mechanism": ""}]}}}
    ),
    "duplicate_labels": json.dumps(
        {
            "version": 1,
            "suites": {
                SUITE: {
                    "expected_failures": [
                        {"label": "x", "mechanism": "pid-liveness"},
                        {"label": "x", "mechanism": "meta-probe"},
                    ]
                }
            }
        }
    ),
}


@pytest.mark.parametrize(
    "payload", _MALFORMED_PAYLOADS.values(), ids=_MALFORMED_PAYLOADS.keys()
)
def test_malformed_manifest_fails_closed(tmp_path: Path, payload: str) -> None:
    path = tmp_path / "manifest.json"
    path.write_text(payload, encoding="utf-8")
    completed = _run(SUITE, "--manifest", str(path), "--label", "x")
    assert completed.returncode == 2
    assert "manifest_malformed" in completed.stderr
    if payload in (
        _MALFORMED_PAYLOADS["unsupported_version"],
        _MALFORMED_PAYLOADS["missing_version"],
        _MALFORMED_PAYLOADS["boolean_version"],
    ):
        assert "supported integer version 1" in completed.stderr
        with pytest.raises(sef.ManifestMalformed, match="supported integer version 1"):
            sef.load_manifest(path)


def test_checked_in_manifest_loads() -> None:
    assert sef.load_manifest(sef.DEFAULT_MANIFEST)["version"] == 1


def test_extract_fail_labels_preserves_embedded_helper_words() -> None:
    output = "FAIL: setup (wanted behavior) label\n"
    assert sef.extract_fail_labels(output) == ["setup (wanted behavior) label"]


def test_extract_fail_labels_strips_trailing_helper_detail() -> None:
    output = (
        "PASS: all good\n"
        "FAIL: alpha fails (wanted 0, got 2)\n"
        "FAIL: beta fails (missing needle)\n"
        "FAIL: gamma fails (unexpected needle)\n"
        "FAIL: label with (its own) parenthetical renders fine\n"
        "FAIL: multiline detail (wanted [first line\n"
        "second line of detail]\n"
        "random noise FAIL: not at line start\n"
    )
    assert sef.extract_fail_labels(output) == [
        "alpha fails",
        "beta fails",
        "gamma fails",
        "label with (its own) parenthetical renders fine",
        "multiline detail",
    ]


def test_extract_fail_labels_preserves_label_without_detail() -> None:
    assert sef.extract_fail_labels("FAIL: bare failure\n") == ["bare failure"]


def test_extract_fail_labels_allows_empty_label_after_stripping_detail() -> None:
    assert sef.extract_fail_labels("FAIL:  (wanted a label)\n") == [""]


def test_cli_scores_raw_suite_output_end_to_end(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path, {SUITE: _suite("alpha fails", "beta fails")})
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(
        "PASS: one\n"
        "FAIL: alpha fails (wanted 0, got 2)\n"
        "PASS: two\n"
        "FAIL: beta fails\n"
        "some trailing suite noise\n",
        encoding="utf-8",
    )
    completed = _run(SUITE, "--manifest", str(manifest), "--output", str(baseline))
    assert completed.returncode == 0
    assert completed.stderr == ""


def test_cli_rejects_distinct_fail_lines_that_collapse_to_one_label(
    tmp_path: Path,
) -> None:
    manifest = _manifest(tmp_path, {SUITE: _suite("boundary check")})
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(
        "FAIL: boundary check (wanted gone)\n"
        "FAIL: boundary check (wanted present)\n",
        encoding="utf-8",
    )

    completed = _run(SUITE, "--manifest", str(manifest), "--output", str(baseline))

    assert completed.returncode != 0
    assert "observed_output_ambiguous" in completed.stderr
    assert "PASS" not in completed.stdout


def test_cli_allows_repeated_identical_fail_line(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path, {SUITE: _suite("boundary check")})
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(
        "FAIL: boundary check (wanted gone)\n"
        "FAIL: boundary check (wanted gone)\n",
        encoding="utf-8",
    )

    completed = _run(SUITE, "--manifest", str(manifest), "--output", str(baseline))

    assert completed.returncode == 0
    assert completed.stderr == ""
