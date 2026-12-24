from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).resolve().parents[1] / "single_family_docs_batch.py"
SPEC = importlib.util.spec_from_file_location("single_family_docs_batch_under_test", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
batch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(batch)

HEAD = "a" * 40
OTHER_HEAD = "b" * 40
SCHEMA = "claude-toolkit.single-family-docs-batch.v2"


def merge_token(
    repo: str = "example/repo",
    pr: int = 7,
    head: str = HEAD,
) -> str:
    return f"{repo}#{pr}@{head}"


def digest(
    repo: str = "example/repo",
    pr: int = 7,
    head: str = HEAD,
) -> str:
    """One intent-log line, as merge-pr.sh appends it before the merge."""
    return f"merge-pr: single_family_docs https://github.com/{repo}/pull/{pr} head={head}"


def out(first: str, *body: str) -> str:
    """A lane output: `first`, a blank line, the body lines, then the INTERVAL record."""
    return first + "\n\n" + "".join(line + "\n" for line in body) + "INTERVAL: none\n"


def lane_with_output(tmp_path: Path, text: str, model: str = "gpt-5.6-sol") -> Path:
    envelope, output = lane_result(tmp_path, model)
    output.write_text(text, encoding="utf-8")
    return envelope


def rebind_output(receipt: Path, output: Path, text: str) -> None:
    """Rewrite the output and re-bind its hash, as if written before a rule existed."""
    output.write_text(text, encoding="utf-8")
    rewrite_json(receipt, output_sha256=hashlib.sha256(output.read_bytes()).hexdigest())


def lane_result(
    tmp_path: Path,
    model: str = "gpt-5.6-sol",
    verdict: str = "APPROVE",
    *,
    completion_state: str = "completed",
    exit_status: int = 0,
    entries: tuple[str, ...] | None = None,
) -> tuple[Path, Path]:
    stem = model.replace("/", "-")
    tmp_path.mkdir(parents=True, exist_ok=True)
    output = tmp_path / f"{stem}.output.md"
    reviewed = entries if entries is not None else (merge_token(),)
    output.write_text(
        f"VERDICT: {verdict}\n\nReviewed merges:\n"
        + "\n".join(reviewed)
        + "\n\nINTERVAL: none\n",
        encoding="utf-8",
    )
    envelope = tmp_path / f"{stem}.json"
    envelope.write_text(json.dumps({
        "schema": "lane-result/v1",
        "requested_model": model,
        "served_model": model,
        "completion_state": completion_state,
        "exit_status": exit_status,
        "output_path": str(output),
        "handback_path": str(tmp_path / "handback"),
        "raw_output_path": str(tmp_path / "events.jsonl"),
    }), encoding="utf-8")
    return envelope, output


def write_receipt(
    tmp_path: Path,
    merge_log: str = "",
    model: str = "gpt-5.6-sol",
    verdict: str = "APPROVE",
    name: str = "receipt.json",
    entries: tuple[str, ...] | None = None,
) -> tuple[Path, Path, Path]:
    envelope, output = lane_result(tmp_path, model, verdict, entries=entries)
    receipt = tmp_path / name
    batch.write_receipt(merge_log or digest() + "\n", envelope, receipt)
    return receipt, envelope, output


def rewrite_json(path: Path, **changes: object) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    document.update(changes)
    path.write_text(json.dumps(document), encoding="utf-8")


def bind_envelope_hash(receipt: Path, envelope: Path) -> None:
    document = json.loads(receipt.read_text(encoding="utf-8"))
    document["envelope_sha256"] = hashlib.sha256(envelope.read_bytes()).hexdigest()
    receipt.write_text(json.dumps(document), encoding="utf-8")


def test_exact_merge_digest_grammar_parses_identity_without_family():
    parsed = batch.parse_merge_digests(digest() + "\n")

    assert parsed == frozenset({batch.MergeEntry("example/repo", 7, HEAD)})
    assert next(iter(parsed)).token() == merge_token()


def test_any_nonblank_unparseable_owned_log_line_refuses():
    with pytest.raises(batch.Refusal, match="single_family_docs_digest_malformed: line 1"):
        batch.parse_merge_digests("unmarked corruption\n")


def test_unparseable_marked_line_refuses_by_name():
    with pytest.raises(batch.Refusal, match="single_family_docs_digest_malformed: line 1"):
        batch.parse_merge_digests(digest() + " family=claude")


def test_zero_merges_with_no_receipt_passes():
    assert batch.check_close("", []).passed is True


def test_missing_receipt_refuses_when_owned_log_has_a_merge():
    result = batch.check_close(digest() + "\n", [])

    assert result == batch.CheckResult(False, ("single_family_docs_batch_receipt_missing",))


def test_writer_binds_gpt_envelope_output_verdict_and_all_entries(tmp_path):
    log = digest() + "\n" + digest("other/repo", 8, OTHER_HEAD) + "\n"
    tokens = (merge_token(), merge_token("other/repo", 8, OTHER_HEAD))
    receipt, envelope, output = write_receipt(tmp_path, log, entries=tokens)

    document = json.loads(receipt.read_text(encoding="utf-8"))
    assert document == {
        "schema": SCHEMA,
        "verdict": "APPROVE",
        "envelope_path": str(envelope),
        "envelope_sha256": hashlib.sha256(envelope.read_bytes()).hexdigest(),
        "output_path": str(output),
        "output_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "entries": [
            {"repo": "example/repo", "pr": 7, "head": HEAD},
            {"repo": "other/repo", "pr": 8, "head": OTHER_HEAD},
        ],
    }
    assert batch.check_close(log, [receipt.read_text(encoding="utf-8")]) == batch.CheckResult(True, ())


def test_writer_requires_gpt_family_lane(tmp_path):
    envelope, _ = lane_result(tmp_path, "claude-sonnet-5-5")
    with pytest.raises(batch.Refusal, match="single_family_docs_batch_reviewing_family_not_gpt"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_fixed_model_id_to_family_map_is_explicit():
    assert batch.MODEL_FAMILIES == {
        "claude-sonnet-5-5": "claude",
        "anthropic/claude-sonnet-5-5": "claude",
        "claude-opus-5-5": "claude",
        "anthropic/claude-opus-5-5": "claude",
        "gpt-5.6-sol": "gpt",
        "openai-codex/gpt-5.6-sol": "gpt",
        "gpt-6-sol": "gpt",
        "openai-codex/gpt-6-sol": "gpt",
        "gpt-6.1-sol": "gpt",
        "openai-codex/gpt-6.1-sol": "gpt",
    }


@pytest.mark.parametrize("model", ["gpt-6.1-sol", "openai-codex/gpt-6.1-sol"])
def test_a_gpt_6_1_sol_lane_is_accepted(tmp_path, model):
    """The shipped pool defaults pick openai-codex/gpt-6.1-sol, so a batch lane it serves counts as GPT."""
    log = digest() + "\n"
    receipt, _, _ = write_receipt(tmp_path, log, model=model)
    assert json.loads(receipt.read_text(encoding="utf-8"))["verdict"] == "APPROVE"
    assert batch.check_close(log, [receipt.read_text(encoding="utf-8")]) == batch.CheckResult(True, ())


def test_unknown_model_refuses(tmp_path):
    envelope, _ = lane_result(tmp_path, "gpt-future")
    with pytest.raises(batch.Refusal, match="single_family_docs_batch_model_unknown"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_check_rehashes_output_and_refuses_an_edit(tmp_path):
    receipt, _, output = write_receipt(tmp_path)
    output.write_text("Changed after review\nVERDICT: APPROVE\n", encoding="utf-8")

    result = batch.check_close(digest() + "\n", [receipt.read_text(encoding="utf-8")])

    assert result.reasons == ("single_family_docs_batch_output_sha256_mismatch",)


def test_check_refuses_sha_bound_output_that_reviews_an_unrelated_merge(tmp_path):
    receipt, _, output = write_receipt(tmp_path)
    output.write_text(
        f"VERDICT: APPROVE\nReviewed: {merge_token('other/repo', 8, OTHER_HEAD)}\nINTERVAL: none\n",
        encoding="utf-8",
    )
    rewrite_json(receipt, output_sha256=hashlib.sha256(output.read_bytes()).hexdigest())

    result = batch.check_close(digest() + "\n", [receipt.read_text(encoding="utf-8")])

    assert result.reasons == (f"single_family_docs_batch_output_missing_entry: {merge_token()}",)


def test_check_rehashes_envelope_and_refuses_an_edit(tmp_path):
    receipt, envelope, _ = write_receipt(tmp_path)
    rewrite_json(envelope, requested_model="changed")

    result = batch.check_close(digest() + "\n", [receipt.read_text(encoding="utf-8")])

    assert result.reasons == ("single_family_docs_batch_envelope_sha256_mismatch",)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"completion_state": "failed"}, "single_family_docs_batch_completion_state_not_completed"),
        ({"exit_status": 1}, "single_family_docs_batch_exit_status_not_zero"),
        ({"served_model": "future-model"}, "single_family_docs_batch_model_unknown: 'future-model'"),
        ({"served_model": "claude-sonnet-5-5"}, "single_family_docs_batch_reviewing_family_not_gpt"),
        ({"output_path": "/not/the/recorded/output"}, "single_family_docs_batch_output_path_mismatch"),
    ],
)
def test_check_revalidates_lane_envelope_fields(tmp_path, changes, reason):
    receipt, envelope, _ = write_receipt(tmp_path)
    rewrite_json(envelope, **changes)
    bind_envelope_hash(receipt, envelope)

    result = batch.check_close(digest() + "\n", [receipt.read_text(encoding="utf-8")])

    assert result.reasons == (reason,)


def test_changes_verdict_is_recorded_but_cannot_close(tmp_path):
    receipt, _, _ = write_receipt(tmp_path, verdict="CHANGES")

    result = batch.check_close(digest() + "\n", [receipt.read_text(encoding="utf-8")])

    assert result.reasons == (
        "single_family_docs_batch_receipt_verdict_not_approve: CHANGES",
    )


def test_verdict_is_the_first_nonblank_line_with_interval_last(tmp_path):
    envelope = lane_with_output(tmp_path, out("VERDICT: APPROVE", f"Reviewed: {merge_token()}"))

    receipt = tmp_path / "receipt.json"
    batch.write_receipt(digest(), envelope, receipt)

    assert json.loads(receipt.read_text(encoding="utf-8"))["verdict"] == "APPROVE"


def test_leading_blank_lines_are_skipped(tmp_path):
    envelope = lane_with_output(tmp_path, "\n  \n" + out("VERDICT: APPROVE", merge_token()))

    receipt = tmp_path / "receipt.json"
    batch.write_receipt(digest(), envelope, receipt)

    assert json.loads(receipt.read_text(encoding="utf-8"))["verdict"] == "APPROVE"


def test_quoted_approve_before_own_changes_refuses(tmp_path):
    envelope = lane_with_output(
        tmp_path,
        f"Quoted from doc:\nVERDICT: APPROVE\n\n{merge_token()}\nVERDICT: CHANGES\nINTERVAL: none\n",
    )

    with pytest.raises(batch.Refusal, match="^single_family_docs_batch_output_verdict_not_first$"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_heading_verdict_form_refuses(tmp_path):
    envelope = lane_with_output(tmp_path, out("## Verdict: APPROVE", merge_token()))

    with pytest.raises(batch.Refusal, match="^single_family_docs_batch_output_verdict_not_first$"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_trailing_whitespace_after_the_verdict_is_allowed(tmp_path):
    envelope = lane_with_output(tmp_path, out("VERDICT: APPROVE  ", merge_token()))

    receipt = tmp_path / "receipt.json"
    batch.write_receipt(digest(), envelope, receipt)

    assert json.loads(receipt.read_text(encoding="utf-8"))["verdict"] == "APPROVE"


def test_verdict_with_trailing_text_refuses(tmp_path):
    envelope = lane_with_output(tmp_path, out("VERDICT: APPROVE (with notes)", merge_token()))

    with pytest.raises(batch.Refusal, match="^single_family_docs_batch_output_verdict_not_first$"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_later_verdict_line_refuses_as_conflict(tmp_path):
    envelope = lane_with_output(tmp_path, out("VERDICT: APPROVE", merge_token(), "VERDICT: CHANGES"))

    with pytest.raises(batch.Refusal, match="^single_family_docs_batch_output_verdict_conflict: line 4$"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_structured_request_changes_after_approve_refuses(tmp_path):
    contradictory = out(
        "VERDICT: APPROVE",
        merge_token(),
        "## Verdict: REQUEST CHANGES",
        "### Issues",
        "- [BUG] roadmaps/x.md:1 — text",
    )
    envelope = lane_with_output(tmp_path, contradictory)
    with pytest.raises(batch.Refusal, match="^single_family_docs_batch_output_verdict_conflict: line 4$"):
        batch.write_receipt(digest(), envelope, tmp_path / "refused.json")

    # A receipt bound before the closed grammar existed is re-derived at check.
    receipt, _, output = write_receipt(tmp_path / "bound")
    rebind_output(receipt, output, contradictory)

    result = batch.check_close(digest() + "\n", [receipt.read_text(encoding="utf-8")])

    assert result.reasons == ("single_family_docs_batch_output_verdict_conflict: line 4",)


def test_bug_line_under_approve_refuses(tmp_path):
    envelope = lane_with_output(
        tmp_path, out("VERDICT: APPROVE", merge_token(), "- [BUG] roadmaps/x.md:1 — text")
    )

    with pytest.raises(batch.Refusal, match="^single_family_docs_batch_output_bug_line: line 4$"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


@pytest.mark.parametrize(
    "line",
    ["- [BUG] roadmaps/x.md:1 — text", "* [BUG] roadmaps/x.md:1 — text", "  - [BUG] roadmaps/x.md:1"],
)
def test_bug_line_shapes(tmp_path, line):
    envelope = lane_with_output(tmp_path, out("VERDICT: APPROVE", merge_token(), line))

    with pytest.raises(batch.Refusal, match="^single_family_docs_batch_output_bug_line: line 4$"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_verdict_shape_is_case_insensitive_and_anchored(tmp_path):
    lowered = lane_with_output(tmp_path / "a", out("VERDICT: APPROVE", merge_token(), "  Verdict: approve"))
    with pytest.raises(batch.Refusal, match="^single_family_docs_batch_output_verdict_conflict: line 4$"):
        batch.write_receipt(digest(), lowered, tmp_path / "a.json")

    quoted = lane_with_output(tmp_path / "b", out("VERDICT: APPROVE", merge_token(), "> VERDICT: APPROVE"))
    batch.write_receipt(digest(), quoted, tmp_path / "b.json")

    assert json.loads((tmp_path / "b.json").read_text(encoding="utf-8"))["verdict"] == "APPROVE"


def test_bug_line_under_changes_refuses(tmp_path):
    envelope = lane_with_output(
        tmp_path, out("VERDICT: CHANGES", merge_token(), "- [BUG] roadmaps/x.md:1 — text")
    )

    with pytest.raises(batch.Refusal, match="^single_family_docs_batch_output_bug_line: line 4$"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_check_rederives_the_verdict_from_the_first_line(tmp_path):
    receipt, _, output = write_receipt(tmp_path)
    output.write_text(out("VERDICT: CHANGES", merge_token(), "VERDICT: APPROVE"), encoding="utf-8")

    result = batch.check_close(digest() + "\n", [receipt.read_text(encoding="utf-8")])

    assert result.reasons == ("single_family_docs_batch_output_sha256_mismatch",)

    rebind_output(receipt, output, out("VERDICT: CHANGES", merge_token()))
    result = batch.check_close(digest() + "\n", [receipt.read_text(encoding="utf-8")])

    assert result.reasons == ("single_family_docs_batch_verdict_mismatch",)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(out("VERDICT: APPROVE", f"I reviewed {merge_token()}."), id="end-of-line"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed {merge_token()}. Next"), id="then-a-sentence"),
        pytest.param(f"VERDICT: APPROVE\n\nI reviewed {merge_token()}.", id="end-of-output"),
        pytest.param(out("VERDICT: APPROVE", f'I reviewed "{merge_token()}."'), id="double-quoted"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed ({merge_token()}.)"), id="parenthesized"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed *{merge_token()}.*"), id="emphasis-star"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed '{merge_token()}.'"), id="single-quoted"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed [{merge_token()}.]"), id="bracketed"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed *{merge_token()}._*"), id="emphasis-star-underscore"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed \u201c{merge_token()}.\u201d"), id="curly-double-quoted"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed \u2018{merge_token()}.\u2019"), id="curly-single-quoted"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed `{merge_token()}.`"), id="backticked"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed {{{merge_token()}.}}"), id="braced"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed \u00ab{merge_token()}.\u00bb"), id="guillemets"),
        pytest.param(out("VERDICT: APPROVE", f"I reviewed \u300c{merge_token()}.\u300d"), id="corner-bracketed"),
    ],
)
def test_token_may_end_a_sentence(tmp_path, text):
    envelope = lane_with_output(tmp_path, text)

    receipt = tmp_path / "receipt.json"
    batch.write_receipt(digest(), envelope, receipt)

    assert json.loads(receipt.read_text(encoding="utf-8"))["entries"] == [
        {"repo": "example/repo", "pr": 7, "head": HEAD}
    ]
    assert batch.check_close(digest() + "\n", [receipt.read_text(encoding="utf-8")]) == batch.CheckResult(True, ())


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(merge_token() + ".forged-suffix", id="forged-suffix"),
        pytest.param(merge_token() + ".x", id="dot-x"),
        pytest.param("x." + merge_token(), id="x-dot-prefix"),
        # A bare `x.` is absorbed into the owner component; after `a/` only the
        # lookbehind keeps `example/...` from counting.
        pytest.param("see a/x." + merge_token(), id="path-x-dot-prefix"),
        pytest.param(merge_token() + ".. Next", id="two-dots"),
        pytest.param(merge_token() + ".)x", id="dot-paren-x"),
        pytest.param(merge_token() + '."y', id="dot-quote-y"),
        pytest.param(merge_token() + ".\u201dx", id="dot-curly-quote-x"),
        pytest.param(merge_token() + ".`y", id="dot-backtick-y"),
        pytest.param(merge_token() + ".}z", id="dot-brace-z"),
    ],
)
def test_token_glued_by_a_dot_is_not_a_token(tmp_path, line):
    text = out("VERDICT: APPROVE", line)
    envelope = lane_with_output(tmp_path / "write", text)

    with pytest.raises(batch.Refusal, match=f"single_family_docs_batch_output_missing_entry: {merge_token()}"):
        batch.write_receipt(digest(), envelope, tmp_path / "write" / "receipt.json")

    # The close: bind that output into a receipt written before this rule existed.
    receipt, _, output = write_receipt(tmp_path / "close")
    rebind_output(receipt, output, text)

    assert batch.check_close(digest() + "\n", [receipt.read_text(encoding="utf-8")]) == batch.CheckResult(
        False, (f"single_family_docs_batch_output_missing_entry: {merge_token()}",)
    )


def test_token_followed_by_a_slash_is_not_a_token(tmp_path):
    envelope = lane_with_output(tmp_path, out("VERDICT: APPROVE", merge_token() + "/files"))

    with pytest.raises(batch.Refusal, match=f"single_family_docs_batch_output_missing_entry: {merge_token()}"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


@pytest.mark.parametrize("wrap", ["`{}`", "**{}**"])
def test_token_in_backticks_or_bold_counts(tmp_path, wrap):
    envelope = lane_with_output(tmp_path, out("VERDICT: APPROVE", wrap.format(merge_token())))

    receipt = tmp_path / "receipt.json"
    batch.write_receipt(digest(), envelope, receipt)

    assert json.loads(receipt.read_text(encoding="utf-8"))["verdict"] == "APPROVE"


def test_head_must_be_the_full_40_hex(tmp_path):
    envelope = lane_with_output(tmp_path, out("VERDICT: APPROVE", merge_token()[:-1]))

    with pytest.raises(batch.Refusal, match=f"single_family_docs_batch_output_missing_entry: {merge_token()}"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_over_coverage_of_an_unmerged_head_passes(tmp_path, capsys):
    merge_log = tmp_path / "single-family-docs-merges.log"
    merge_log.write_text(digest() + "\n" + digest(head=OTHER_HEAD) + "\n", encoding="utf-8")
    envelope = lane_with_output(
        tmp_path,
        out(
            "VERDICT: APPROVE",
            f"{merge_token()} did not merge (refused at GitHub).",
            f"{merge_token(head=OTHER_HEAD)} merged.",
        ),
    )
    receipt = tmp_path / "receipt.json"

    assert batch.main(["write", str(merge_log), str(envelope), str(receipt)]) == 0
    assert batch.main(["check", str(merge_log), str(receipt)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "WROTE: single-family docs batch receipt for 2 merge(s)",
        "PASS: single-family docs batch receipt covers 2 merge(s)",
    ]


def test_partial_coverage_refuses_by_name(tmp_path):
    receipt, _, _ = write_receipt(tmp_path)
    log = digest() + "\n" + digest(head=OTHER_HEAD) + "\n"

    result = batch.check_close(log, [receipt.read_text(encoding="utf-8")])

    assert result.reasons == (
        f"single_family_docs_batch_receipt_missing_merge: {merge_token(head=OTHER_HEAD)}",
    )


def test_malformed_log_line_refuses_by_line_number():
    result = batch.check_close(digest() + "\ngarbage\n", [])

    assert result.reasons == ("single_family_docs_digest_malformed: line 2",)


def test_duplicate_coverage_refuses(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first, _, _ = write_receipt(tmp_path / "a")
    second, _, _ = write_receipt(tmp_path / "b", model="gpt-6-sol")

    result = batch.check_close(
        digest() + "\n",
        [first.read_text(encoding="utf-8"), second.read_text(encoding="utf-8")],
    )

    assert result.reasons == (f"single_family_docs_batch_receipt_duplicate_coverage: {merge_token()}",)


def test_check_runs_no_subprocess():
    source = MODULE_PATH.read_text(encoding="utf-8")

    assert "subprocess" not in batch.__dict__
    assert "import subprocess" not in source


def test_output_must_name_every_logged_entry(tmp_path):
    envelope, _ = lane_result(tmp_path, entries=(merge_token("other/repo", 8, OTHER_HEAD),))

    with pytest.raises(batch.Refusal, match=f"single_family_docs_batch_output_missing_entry: {merge_token()}"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_output_entry_name_must_be_an_exact_token(tmp_path):
    envelope, _ = lane_result(tmp_path, entries=("prefix" + merge_token(),))

    with pytest.raises(batch.Refusal, match=f"single_family_docs_batch_output_missing_entry: {merge_token()}"):
        batch.write_receipt(digest(), envelope, tmp_path / "receipt.json")


def test_bad_receipt_json_refuses_by_name():
    result = batch.check_close(digest() + "\n", ["{"])

    assert result.reasons == ("single_family_docs_batch_receipt_bad_json",)


def test_cli_reads_owned_log_and_sha_bound_receipt(tmp_path, capsys):
    merge_log = tmp_path / "single-family-docs-merges.log"
    merge_log.write_text(digest() + "\n", encoding="utf-8")
    receipt, _, _ = write_receipt(tmp_path)

    exit_code = batch.main(["check", str(merge_log), str(receipt)])

    assert exit_code == 0
    assert capsys.readouterr().out == "PASS: single-family docs batch receipt covers 1 merge(s)\n"


def test_cli_missing_owned_log_with_no_receipt_passes(tmp_path, capsys):
    merge_log = tmp_path / "single-family-docs-merges.log"

    exit_code = batch.main(["check", str(merge_log), str(tmp_path / "absent.json")])

    assert exit_code == 0
    assert capsys.readouterr().out == "PASS: single-family docs batch receipt covers 0 merge(s)\n"


def test_cli_unreadable_owned_log_refuses_by_name(tmp_path, capsys):
    merge_log = tmp_path / "single-family-docs-merges.log"
    merge_log.mkdir()

    exit_code = batch.main(["check", str(merge_log), str(tmp_path / "absent.json")])

    assert exit_code == 1
    assert capsys.readouterr().out.startswith(
        f"REFUSE: single_family_docs_merge_log_unreadable: {merge_log}:"
    )


def test_cli_owned_log_with_no_receipt_refuses(tmp_path, capsys):
    merge_log = tmp_path / "single-family-docs-merges.log"
    merge_log.write_text(digest() + "\n", encoding="utf-8")

    exit_code = batch.main(["check", str(merge_log), str(tmp_path / "absent.json")])

    assert exit_code == 1
    assert capsys.readouterr().out == "REFUSE: single_family_docs_batch_receipt_missing\n"
