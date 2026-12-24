#!/usr/bin/env python3
"""Score a lane's sandboxed suite baseline against the checked-in
sandbox-expected-failure manifest by SET EQUALITY.

Origin: on 2026-09-22 a build lane ran ``bash test-launch-seat.sh`` inside
the restricted lane sandbox, observed 401 PASS / 13 FAIL, and STOPPED as its brief
instructed — while the identical suite at the identical commit run
unsandboxed prints 414 PASS / 0 FAIL / ALL TESTS PASSED. The 13 are
structural (process enumeration is dead inside the sandbox), but that fact
lived only in hand-written brief prose. The manifest
(``sandbox-expected-failures.json``, beside this file) makes it a checked-in
mechanical fact per suite, and this scorer is the comparison:

PASS  — the observed failing-label set EQUALS the manifest's set.
FAIL  — otherwise, naming the difference in both directions:
        * unexpected_failures: observed labels the manifest does not list
          (a real regression in the lane, or an unrecorded sandbox-blind
          assertion),
        * stale_expected_failures: listed entries NOT observed failing
          (the suite changed; the manifest entry is stale and must be
          re-derived — a stale list is the fail-open this tool exists to
          close).

The importable comparison unit is a collection of failing assertion LABELS
(``score_baseline``); suites differ too much in output format for one parser
to be the API. The CLI edge additionally accepts a suite's raw captured
output and extracts labels from ``FAIL: <label>`` lines
(``extract_fail_labels``), stripping the assert-helper detail parenthetical
(``(wanted ...)`` / ``(missing ...)`` / ``(unexpected ...)``) that carries
volatile values like pids and scratch paths. Distinct source lines that would
strip to one label make the observed output ambiguous and fail closed.

Everything fails closed: an unreadable or malformed manifest and an unknown
suite id never produce a PASS.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

DEFAULT_MANIFEST = Path(__file__).with_name("sandbox-expected-failures.json")

_FAIL_PREFIX = "FAIL: "
# Assert helpers append " (wanted ...)", " (missing ...)", or
# " (unexpected ...)" as the final label detail. Match only that suffix,
# never the same words in an earlier parenthetical. The closing parenthesis
# is optional on this line because helper values themselves may contain
# newlines; splitlines() then sees the helper detail continue on later lines.
_HELPER_DETAIL = re.compile(
    r" \((?:wanted|missing|unexpected) [^)]*\)?$"
)


class ManifestMalformed(Exception):
    """The manifest cannot be trusted; callers must fail closed."""


class SuiteUnknown(Exception):
    """The manifest carries no entry for the requested suite id."""


class ObservedOutputAmbiguous(Exception):
    """The observed failures cannot be reduced safely; callers must fail closed."""


class ScoreResult:
    """One scored baseline: PASS only when both difference sets are empty."""

    def __init__(
        self,
        suite_id: str,
        expected: list[str],
        observed: list[str],
        extra: list[str],
        stale: list[str],
    ) -> None:
        self.suite_id = suite_id
        self.expected = expected
        self.observed = observed
        self.extra = extra
        self.stale = stale

    @property
    def passed(self) -> bool:
        return not self.extra and not self.stale


def extract_fail_labels(output: str) -> list[str]:
    """Return failing assertion labels from a suite's captured raw output.

    Only lines beginning ``FAIL: `` contribute; assert-helper detail
    parentheticals are stripped so a label is stable across runs even when
    the detail carries a pid or a scratch path.
    """
    labels: list[str] = []
    source_by_label: dict[str, str] = {}
    for line in output.splitlines():
        if not line.startswith(_FAIL_PREFIX):
            continue
        source = line[len(_FAIL_PREFIX):]
        text = source
        detail = _HELPER_DETAIL.search(text)
        if detail is not None:
            text = text[: detail.start()]
        previous_source = source_by_label.get(text)
        if previous_source is not None and previous_source != source:
            raise ObservedOutputAmbiguous(
                f"distinct FAIL lines reduce to {text!r}: "
                f"{previous_source!r} and {source!r}"
            )
        source_by_label[text] = source
        labels.append(text)
    return labels


def load_manifest(path: Path) -> dict:
    """Load and structurally validate the manifest; refuse anything off-shape."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestMalformed(f"manifest unreadable: {exc}") from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ManifestMalformed(f"manifest is not valid JSON: {exc}") from None
    if not isinstance(data, dict) or not isinstance(data.get("suites"), dict):
        raise ManifestMalformed("manifest must be an object carrying a 'suites' object")
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ManifestMalformed("manifest must carry supported integer version 1")
    for suite_id, suite in data["suites"].items():
        if not isinstance(suite, dict) or not isinstance(suite.get("expected_failures"), list):
            raise ManifestMalformed(
                f"suite {suite_id!r} must carry an 'expected_failures' list"
            )
        seen: set[str] = set()
        for entry in suite["expected_failures"]:
            if not isinstance(entry, dict):
                raise ManifestMalformed(
                    f"suite {suite_id!r} has a non-object expected_failures entry"
                )
            label = entry.get("label")
            mechanism = entry.get("mechanism")
            if not isinstance(label, str) or not label:
                raise ManifestMalformed(
                    f"suite {suite_id!r} has an entry with a missing or empty 'label'"
                )
            if not isinstance(mechanism, str) or not mechanism:
                raise ManifestMalformed(
                    f"suite {suite_id!r} entry {label!r} has a missing or empty 'mechanism'"
                )
            if label in seen:
                raise ManifestMalformed(
                    f"suite {suite_id!r} lists the label {label!r} more than once"
                )
            seen.add(label)
    return data


def score_baseline(
    suite_id: str, observed_labels: list[str] | set[str], manifest: dict
) -> ScoreResult:
    """Score ``observed_labels`` for ``suite_id`` by set equality.

    Raises SuiteUnknown for a suite id the manifest does not carry; callers
    must treat that as a failure, never a pass.
    """
    if suite_id not in manifest["suites"]:
        raise SuiteUnknown(suite_id)
    expected = {
        entry["label"] for entry in manifest["suites"][suite_id]["expected_failures"]
    }
    observed = set(observed_labels)
    extra = sorted(observed - expected)
    stale = sorted(expected - observed)
    return ScoreResult(suite_id, sorted(expected), sorted(observed), extra, stale)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", help="suite id as keyed in the manifest")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST,
        help="manifest path (default: the checked-in one beside this script)",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--output",
        help="file containing the suite's captured raw output ('-' for stdin)",
    )
    source.add_argument(
        "--label",
        action="append",
        default=None,
        help="one observed failing assertion label; repeatable",
    )
    args = parser.parse_args(argv)

    try:
        manifest = load_manifest(args.manifest)
    except ManifestMalformed as exc:
        print(f"sandbox_scorer_error: manifest_malformed ({exc})", file=sys.stderr)
        return 2

    if args.label is not None:
        observed = args.label
    else:
        if args.output == "-":
            raw = sys.stdin.read()
        else:
            try:
                raw = Path(args.output).read_text(encoding="utf-8")
            except OSError as exc:
                print(
                    f"sandbox_scorer_error: baseline_unreadable ({exc})",
                    file=sys.stderr,
                )
                return 2
        try:
            observed = extract_fail_labels(raw)
        except ObservedOutputAmbiguous as exc:
            print(
                f"sandbox_scorer_error: observed_output_ambiguous ({exc})",
                file=sys.stderr,
            )
            return 2

    try:
        result = score_baseline(args.suite, observed, manifest)
    except SuiteUnknown:
        print(
            f"sandbox_baseline_fail: suite_unknown ({args.suite})",
            file=sys.stderr,
        )
        return 1

    if result.passed:
        print(
            f"PASS: {result.suite_id} sandbox baseline equals the "
            f"{len(result.expected)} expected failure(s)"
        )
        return 0
    if result.extra:
        print(
            "sandbox_baseline_fail: unexpected_failures "
            f"({'; '.join(result.extra)})",
            file=sys.stderr,
        )
    if result.stale:
        print(
            "sandbox_baseline_fail: stale_expected_failures "
            f"({'; '.join(result.stale)})",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
