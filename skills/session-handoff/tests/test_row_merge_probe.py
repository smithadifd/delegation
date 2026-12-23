from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
PROBE = Path(
    os.environ.get(
        "ROW_MERGE_PROBE_TEST_TARGET", ROOT / "skills" / "session-handoff" / "row_merge_probe.py"
    )
)
FIXTURES = Path(__file__).with_name("fixtures") / "row_merge_probe"
SOT = FIXTURES / "mixed_receipts.md"
FAKE_GH = FIXTURES / "fake_gh.py"


def load_probe_module():
    spec = importlib.util.spec_from_file_location("row_merge_probe", PROBE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


UNSTAMPED = (
    "unstamped_merge DI2 acme/toolkit#22 "
    "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb 2026-09-24T11:00:00Z"
)
MISMATCH = (
    "receipt_mismatch DI3 acme/toolkit#33 "
    "cccccccccccccccccccccccccccccccccccccccc 2026-09-24T12:00:00Z "
    "receipt=deadbee@None"
)
RECEIPT_FORM_MISMATCH = (
    "receipt_mismatch DI8 acme/toolkit#97 "
    "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee 2026-09-24T15:00:00Z "
    "receipt=eeeeeee@2026-09-24T14:59:00Z"
)


def run_probe(
    tmp_path: Path, queue: str = "DI", repo: str | None = None,
    sot: Path = SOT, gh_mode: str | None = None, timeout: float | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    call_log = tmp_path / "gh-calls.txt"
    env = os.environ.copy()
    env["FAKE_GH_CALL_LOG"] = str(call_log)
    if gh_mode is not None:
        env["FAKE_GH_MODE"] = gh_mode
    argv = [
        sys.executable,
        str(PROBE),
        str(sot),
        "--queue",
        queue,
        "--gh",
        str(FAKE_GH),
    ]
    if repo is not None:
        argv += ["--repo", repo]
    if timeout is not None:
        argv += ["--timeout", str(timeout)]
    result = subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    calls = call_log.read_text(encoding="utf-8").splitlines() if call_log.exists() else []
    return result, calls


def matrix_sot(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "queue.md"
    path.write_text(text, encoding="utf-8")
    return path


def queue_record(queue: str, row: str, item: str, decision: str = "none yet") -> str:
    return (
        f"## Queue {queue}\n\n"
        "| # | Item | Who | Size | Source | Constraints / gate |\n"
        "|---|---|---|---|---|---|\n"
        f"| {row} | {item} | fixture | S | fixture | TAG: BAU |\n\n"
        f"**{row}**\ncontract: v3\nINTENT: MECHANICAL\nORIGIN: fixture\n"
        "GOAL: verify receipt\nOUTCOME: verified\nQUESTIONS: none\n"
        f"DECISIONS: {decision}\n"
    )


def test_mixed_fixture_keeps_consistent_and_unmerged_rows_quiet(tmp_path):
    result, calls = run_probe(tmp_path)

    assert result.stdout.splitlines() == [
        UNSTAMPED,
        MISMATCH,
        RECEIPT_FORM_MISMATCH,
    ], result.stdout
    assert result.stderr == "", result.stderr
    assert calls == ["11", "22", "33", "44", "55", "88", "97"], f"unexpected queried PRs: {calls}"


def test_live_receipt_grammar_with_consistent_merge_stays_quiet(tmp_path):
    result, calls = run_probe(tmp_path)

    assert "DI6" not in result.stdout, (
        f"DI6's consistent live `RECEIPT MERGED` grammar was reported; output was {result.stdout!r}"
    )
    assert "88" in calls


def test_live_receipt_grammar_time_mismatch_is_reported(tmp_path):
    result, _ = run_probe(tmp_path)

    assert RECEIPT_FORM_MISMATCH in result.stdout.splitlines(), (
        f"DI8's RECEIPT MERGED time disagreement was accepted; output was {result.stdout!r}"
    )


def test_bare_receipt_pr_number_without_repo_is_could_not_verify(tmp_path):
    result, calls = run_probe(tmp_path, "DL")

    assert result.returncode == 2, (
        f"a bare receipt PR number with no --repo must be could-not-verify, "
        f"got {result.returncode}: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    assert "could_not_verify DL1 pr_repo_unknown" in result.stderr, result.stderr
    assert calls == [], f"a row with no resolvable repo must never query gh: {calls}"


def test_bare_receipt_pr_number_resolved_via_repo_flag(tmp_path):
    result, calls = run_probe(tmp_path, "DL", repo="acme/toolkit")

    assert result.returncode == 0, (
        f"DL1's --repo-resolved receipt is consistent and should stay quiet, "
        f"got {result.returncode}: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    assert result.stdout == "", result.stdout
    assert calls == ["514"], calls


def test_explicit_pr_field_without_receipt_emits_unstamped_finding(tmp_path):
    result, calls = run_probe(tmp_path)

    assert UNSTAMPED in result.stdout.splitlines(), (
        f"the explicit PR field lacked its unstamped finding; output was {result.stdout!r}"
    )
    assert "22" in calls, f"the explicit PR field was not verified: {calls}"


def test_explicit_pr_field_accepts_tbc_with_bare_number(tmp_path):
    result, calls = run_probe(tmp_path, "DP", repo="acme/toolkit")

    assert result.returncode == 0, (
        f"an open pull request in the explicit field should stay quiet, "
        f"got {result.returncode}: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    assert calls == ["77"], (
        f"the PR: TBC / #77 field was not resolved through --repo: {calls}"
    )


def test_explicit_pr_field_without_reference_stays_quiet(tmp_path):
    result, calls = run_probe(tmp_path, "DN")

    assert result.returncode == 0, (
        f"explicit no-PR values should stay quiet, got {result.returncode}: "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    assert "could_not_verify" not in result.stderr, result.stderr
    assert calls == [], f"no-PR values must never query gh: {calls}"

    probe = load_probe_module()
    rows = probe.discover_rows(SOT.read_text(encoding="utf-8"), "DN")
    assert [probe.row_prs(row, None) for row in rows] == [
        ([], False),
        ([], False),
        ([], False),
    ]


def test_wrong_commit_emits_receipt_mismatch(tmp_path):
    result, _ = run_probe(tmp_path)

    assert MISMATCH in result.stdout.splitlines(), (
        f"DI3's wrong receipt commit was accepted; output was {result.stdout!r}"
    )

def test_merged_form_ignores_stamp_vs_mergedat_disagreement(tmp_path):
    """The `--merged` form's leading stamp is writeback's clock, not GitHub's
    mergedAt; DI5's stamp (13:00) differs from live mergedAt (14:00) but the
    commit matches, so only the commit is comparable and the row must stay
    quiet."""
    result, _ = run_probe(tmp_path)

    assert "DI5" not in result.stdout, (
        f"DI5 was reported despite a matching commit; output was {result.stdout!r}"
    )


def test_invalid_row_does_not_report_rowless_merge(tmp_path):
    result, calls = run_probe(tmp_path)

    assert "99" not in calls, f"row-less merge was queried: {calls}"
    assert "#99" not in result.stdout, f"row-less merge was reported: {result.stdout!r}"


def test_findings_exit_one(tmp_path):
    result, _ = run_probe(tmp_path)

    assert result.returncode == 1, (
        f"findings must map to exit 1, got {result.returncode}: "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )


def test_clean_queue_exits_zero(tmp_path):
    result, calls = run_probe(tmp_path, "DJ")

    assert result.returncode == 0, (
        f"clean queue must map to exit 0, got {result.returncode}: "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    assert result.stdout == "", result.stdout
    assert calls == ["77"], calls


def test_foreign_pr_citation_is_informational_and_exits_zero(tmp_path):
    result, calls = run_probe(tmp_path, "DX")

    assert result.returncode == 0, (
        f"an informational citation changed the exit code to {result.returncode}: "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    assert result.stdout == "informational_reference DX4 homelab-infra#41\n"
    assert result.stderr == ""
    assert calls == [], f"an informational citation must not query gh: {calls}"


def test_receipt_form_reference_is_owned_even_when_unverifiable(tmp_path):
    result, calls = run_probe(tmp_path, "DK")

    assert result.returncode == 2, (
        f"an unverifiable receipt-owned PR must map to exit 2, got {result.returncode}: "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    assert result.stdout == "", result.stdout
    assert "could_not_verify DK1 acme/toolkit#66 gh_failed" in result.stderr
    assert calls == ["66"], f"the receipt-owned PR was not queried: {calls}"


def test_queue_isolation_matrix(tmp_path):
    receipt = (
        "2026-09-24T10:00:00Z DQ1 11 reviewed-head 1111111 "
        "MERGED aaaaaaa"
    )
    cases = [
        ("missing_queue", SOT, "ZZ", 2, "", "could_not_verify queue_missing ZZ", []),
        (
            "malformed_contract",
            queue_record("DQ", "DQ1", "PR: `acme/toolkit#11`").replace("DECISIONS: none yet", "DECISIONS"),
            "DQ", 2, "", "could_not_verify contract_parse_error DQ1:", [],
        ),
        (
            "other_queue_same_pr",
            queue_record("DQ", "DQ1", "PR: `acme/toolkit#11`", receipt)
            + "\n" + queue_record(
                "DR", "DR1", "Cites `acme/toolkit#11`",
                "2026-09-24T10:00:00Z DR1 acme/toolkit#11 reviewed-head 1111111 MERGED deadbee",
            ),
            "DQ", 0, "", "", ["11"],
        ),
        (
            "qualified_and_bare_duplicate",
            queue_record("DQ", "DQ1", "PR: `#11`", receipt.replace("DQ1 11 ", "DQ1 acme/toolkit#11 ")),
            "DQ", 0, "", "", ["11"],
        ),
    ]
    for name, source, queue, code, stdout, stderr, calls_expected in cases:
        case_dir = tmp_path / name
        case_dir.mkdir()
        sot = source if isinstance(source, Path) else matrix_sot(case_dir, source)
        result, calls = run_probe(
            case_dir, queue, sot=sot,
            repo="acme/toolkit" if name in {"other_queue_same_pr", "qualified_and_bare_duplicate"} else None,
        )
        assert result.returncode == code, f"{name}: expected exit {code}, got {result.returncode}: {result.stdout!r} {result.stderr!r}"
        assert result.stdout == stdout, f"{name}: unexpected findings: {result.stdout!r}"
        assert result.stderr.startswith(stderr) if stderr else result.stderr == "", f"{name}: unexpected refusal: {result.stderr!r}"
        assert calls == calls_expected, f"{name}: unexpected gh calls: {calls}"


def test_gh_refusal_matrix(tmp_path):
    sot = matrix_sot(tmp_path, queue_record("DQ", "DQ1", "PR: `acme/toolkit#11`"))
    gh_command = [str(FAKE_GH), "pr", "view", "11", "--repo", "acme/toolkit", "--json", "state,mergeCommit,mergedAt"]
    cases = [
        ("invalid_json", "invalid_json", None, 2, "", "could_not_verify DQ1 acme/toolkit#11 gh_invalid_json acme/toolkit#11: Expecting property name enclosed in double quotes\n"),
        ("timeout", "timeout", 0.5, 2, "", f"could_not_verify DQ1 acme/toolkit#11 gh_failed acme/toolkit#11: Command '{gh_command}' timed out after 0.5 seconds\n"),
        ("non_merged", None, None, 0, "", ""),
        ("missing_fields", "missing_fields", None, 2, "", "could_not_verify DQ1 acme/toolkit#11 merged_pr_missing_merge_fields\n"),
        (
            "merged_without_receipt", None, None, 1,
            "unstamped_merge DQ1 acme/toolkit#11 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa 2026-09-24T10:00:00Z\n",
            "",
        ),
    ]
    for name, mode, timeout, code, stdout, stderr in cases:
        case_dir = tmp_path / name
        case_dir.mkdir()
        case_sot = sot
        if name == "non_merged":
            case_sot = matrix_sot(case_dir, queue_record("DQ", "DQ1", "PR: `acme/toolkit#44`"))
        result, calls = run_probe(case_dir, "DQ", sot=case_sot, gh_mode=mode, timeout=timeout)
        assert result.returncode == code, f"{name}: expected exit {code}, got {result.returncode}: {result.stdout!r} {result.stderr!r}"
        assert result.stdout == stdout, f"{name}: unexpected findings: {result.stdout!r}"
        assert result.stderr == stderr, f"{name}: unexpected refusal: {result.stderr!r}"
        if name != "timeout":
            assert calls == (["44"] if name == "non_merged" else ["11"]), f"{name}: unexpected gh calls: {calls}"


def test_owned_pr_ambiguity_matrix(tmp_path):
    cases = [
        (
            "different_owned_prs",
            queue_record(
                "DQ", "DQ1", "PR: `acme/toolkit#11`",
                "2026-09-24T11:00:00Z DQ1 acme/toolkit#22 reviewed-head 2222222 MERGED bbbbbbb",
            ),
            2, "", "could_not_verify DQ1 multiple_prs acme/toolkit#11,acme/toolkit#22", [],
        ),
        (
            "same_pr_twice",
            queue_record(
                "DQ", "DQ1", "PR: `acme/toolkit#11`",
                "2026-09-24T10:00:00Z DQ1 acme/toolkit#11 reviewed-head 1111111 MERGED aaaaaaa",
            ),
            0, "", "", ["11"],
        ),
    ]
    for name, source, code, stdout, stderr, calls_expected in cases:
        case_dir = tmp_path / name
        case_dir.mkdir()
        result, calls = run_probe(case_dir, "DQ", sot=matrix_sot(case_dir, source))
        assert result.returncode == code, f"{name}: expected exit {code}, got {result.returncode}: {result.stdout!r} {result.stderr!r}"
        assert result.stdout == stdout, f"{name}: unexpected findings: {result.stdout!r}"
        assert result.stderr.startswith(stderr) if stderr else result.stderr == "", f"{name}: unexpected refusal: {result.stderr!r}"
        assert calls == calls_expected, f"{name}: unexpected gh calls: {calls}"
