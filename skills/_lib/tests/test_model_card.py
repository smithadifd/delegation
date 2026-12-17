"""The model card verdict is computed, not judged (skills/_lib/model_card.py).

The scorer reads a stored hits table and stored per-round verdicts; it never
decides whether two findings match. These tests pin that:

* the stored synthetic regression inputs reproduce invented algorithm counts;
* a replay above the bar qualifies, the stored synthetic inputs do not;
* the bar, the guard-row comparison and each count it rests on are guarded
  one by one, on small synthetic replays built in a scratch directory;
* a missing or malformed input is refused by name, never scored as zero;
* the card and recommendation land in the candidate's registry record, which
  the registry validator must accept before anything is written.

Every test reads the stored fixture or scratch files only.
"""

import copy
import dataclasses
import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("registry_baseline")

TESTS_DIR = Path(__file__).resolve().parent
LIB_DIR = TESTS_DIR.parent
GUARD = LIB_DIR.parents[1] / "scripts" / "model-selection.sh"
MODEL_CARD_PY = LIB_DIR / "model_card.py"
POOL_CONFIG_PY = LIB_DIR / "pool_config.py"
SEED = LIB_DIR / "model-registry.json"
SYNTHETIC_INPUTS = TESTS_DIR / "fixtures" / "model_card" / "synthetic-regression"

SYNTHETIC_CANDIDATE = "invented/candidate"
SYNTHETIC_INCUMBENT = "invented/incumbent"
SYNTHETIC_COMPARISON = "invented/comparison"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


model_card = load("model_card_under_test", MODEL_CARD_PY)
pool_config = load("pool_config_for_model_card_tests", POOL_CONFIG_PY)

CANDIDATE = "new/candidate"
INCUMBENT = "inc/incumbent"
COMPARISON = "cmp/comparison"


@pytest.fixture
def job_ids(tmp_path):
    scratch = tmp_path / "shipped-only.json"
    scratch.write_text(json.dumps({"version": 1}), encoding="utf-8")
    config = pool_config.load_pool_config(str(scratch), model_selection_guard=GUARD)
    return model_card.model_registry.job_ids_and_pools(config)[0]


# ---- synthetic replays ------------------------------------------------------------


def finding(finding_id, severity="BUG"):
    return {
        "id": finding_id,
        "severity": severity,
        "location": "x.py:1",
        "summary": f"finding {finding_id}",
    }


def one_review(verdict, findings):
    return {"verdict": verdict, "findings": findings}


def spec(
    round_id,
    klass="code",
    bugs=1,
    cand=0,
    claude=None,
    fp=0,
    nit_match=0,
    inc_nits=0,
    bug_on_nit=0,
    cand_nits=0,
    inc_verdict=None,
    cand_verdict=None,
    claude_verdict=None,
):
    """One round. The incumbent has `bugs` BUGs (and `inc_nits` NITs). The
    candidate finds the first `cand` of them as BUGs, the next `nit_match` as
    NITs, adds `fp` BUG claims that match nothing, `bug_on_nit` BUG claims that
    match incumbent NITs and `cand_nits` unmatched NITs. `claude` is the
    number the comparison reviewer finds, or None when it did not review."""
    base = "REQUEST_CHANGES" if bugs else "APPROVE"
    inc = [finding(f"S{i}") for i in range(1, bugs + 1)] + [
        finding(f"N{i}", "NIT") for i in range(1, inc_nits + 1)
    ]
    cand_findings = [finding(f"G{i}") for i in range(1, cand + 1)]
    cand_findings += [finding(f"M{i}", "NIT") for i in range(1, nit_match + 1)]
    cand_findings += [finding(f"F{i}") for i in range(1, fp + 1)]
    cand_findings += [finding(f"H{i}") for i in range(1, bug_on_nit + 1)]
    cand_findings += [finding(f"U{i}", "NIT") for i in range(1, cand_nits + 1)]
    cand_hits = [(f"S{i}", f"G{i}") for i in range(1, cand + 1)]
    cand_hits += [(f"S{cand + i}", f"M{i}") for i in range(1, nit_match + 1)]
    cand_hits += [(f"N{i}", f"H{i}") for i in range(1, bug_on_nit + 1)]
    comparison = None
    comparison_hits = []
    if claude is not None:
        comparison = one_review(
            claude_verdict or base, [finding(f"C{i}") for i in range(1, claude + 1)]
        )
        comparison_hits = [(f"S{i}", f"C{i}") for i in range(1, claude + 1)]
    return {
        "round": {
            "id": round_id,
            "class": klass,
            "incumbent": one_review(inc_verdict or base, inc),
            "candidate": one_review(cand_verdict or base, cand_findings),
            "comparison": comparison,
        },
        "candidate_hits": [(round_id, i, f) for i, f in cand_hits],
        "comparison_hits": [(round_id, i, f) for i, f in comparison_hits],
    }


def hit_entry(hit):
    return {"round": hit[0], "incumbent": hit[1], "finding": hit[2], "basis": "same file and substance"}


def build(specs, job="review"):
    replay = {
        "version": 1,
        "candidate": CANDIDATE,
        "incumbent": INCUMBENT,
        "comparison": COMPARISON,
        "job": job,
        "card": {"id": "card-one", "as_of": "2026-10-20", "source": "a scratch replay"},
        "rounds": [s["round"] for s in specs],
    }
    hits = {
        "version": 1,
        "candidate": [hit_entry(h) for s in specs for h in s["candidate_hits"]],
        "comparison": [hit_entry(h) for s in specs for h in s["comparison_hits"]],
    }
    return replay, hits


def write_inputs(directory, replay, hits):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "replay.json").write_text(json.dumps(replay), encoding="utf-8")
    (directory / "hits.json").write_text(json.dumps(hits), encoding="utf-8")
    return directory


def scored(tmp_path, specs):
    replay, hits = build(specs)
    return model_card.score(model_card.load_replay(write_inputs(tmp_path / "in", replay, hits)))


# Exactly half the incumbent's BUGs (2 of 4) and a guard tie (1 and 1): the
# narrowest replay that qualifies.
def at_the_bar():
    return [
        spec("g1", "guard", bugs=2, cand=1, claude=1),
        spec("c1", "code", bugs=2, cand=1, claude=None),
    ]


# ---- stored synthetic regression inputs; not model-performance evidence --------------


@pytest.fixture(scope="module")
def synthetic():
    replay = model_card.load_replay(SYNTHETIC_INPUTS)
    return replay, model_card.score(replay)


def test_synthetic_bug_recall_is_2_of_6(synthetic):
    _, result = synthetic
    n = result.numbers
    assert (n["rounds"], n["incumbent_bugs"], n["bugs_found"]) == (4, 6, 2)
    assert n["bug_recall"] == pytest.approx(2 / 6, abs=1e-4)
    assert round(100 * n["bugs_found"] / n["incumbent_bugs"]) == 33


def test_synthetic_counting_nit_rated_matches_is_4_of_6(synthetic):
    _, result = synthetic
    assert result.numbers["bugs_found_incl_nit"] == 4
    assert result.numbers["bug_recall_incl_nit"] == pytest.approx(4 / 6, abs=1e-4)


def test_synthetic_verdict_agreement_is_2_of_4(synthetic):
    _, result = synthetic
    n = result.numbers
    assert (n["verdict_agreed"], n["rounds"]) == (2, 4)
    assert n["verdict_agreement"] == 0.5
    assert (n["rejected_rounds"], n["rejected_flagged"]) == (3, 1)


def test_synthetic_has_4_bug_claims_and_1_false_positive(synthetic):
    _, result = synthetic
    assert result.numbers["bug_claims"] == 4
    assert result.numbers["false_positives"] == 1


def test_synthetic_guard_row_figures(synthetic):
    _, result = synthetic
    n = result.numbers
    assert (n["guard_rounds"], n["guard_incumbent_bugs"], n["guard_bugs_found"]) == (2, 4, 2)
    assert n["guard_bug_recall"] == 0.5
    assert (n["guard_verdict_agreed"], n["guard_verdict_agreement"]) == (1, 0.5)
    assert (n["guard_rejected_rounds"], n["guard_rejected_flagged"]) == (2, 1)


@pytest.mark.parametrize("klass, expected", [
    ("guard", model_card.Tally(2, 4, 2, 3, 2, 0, 1, 2, 1)),
    ("code", model_card.Tally(1, 2, 0, 1, 2, 1, 0, 1, 0)),
    ("light", model_card.Tally(1, 0, 0, 0, 0, 0, 1, 0, 0)),
])
def test_synthetic_per_class_counts(synthetic, klass, expected):
    _, result = synthetic
    assert result.by_class[klass] == expected


def test_the_comparison_reviewer_is_counted_on_the_rounds_it_reviewed(synthetic):
    _, result = synthetic
    n = result.numbers
    # Round u has two incumbent BUGs but no comparison review.
    assert (n["comparison_rounds"], n["comparison_verdict_agreed"]) == (3, 2)
    assert (n["comparison_incumbent_bugs"], n["comparison_bugs_found"]) == (4, 2)
    assert n["comparison_bug_recall"] == 0.5
    assert n["comparison_verdict_agreement"] == pytest.approx(2 / 3, abs=1e-4)
    assert n["paired_guard_incumbent_bugs"] == 2
    assert (n["paired_guard_bugs_found"], n["comparison_paired_guard_bugs_found"]) == (1, 1)


def test_synthetic_does_not_qualify_and_the_reason_carries_the_numbers(synthetic):
    replay, result = synthetic
    assert result.verdict == "not-qualify"
    assert "2 of 6" in result.reasons[0] and "33%" in result.reasons[0]
    assert result.reasons[0].endswith("missed")
    assert result.reasons[1].endswith("met")
    assert (replay.candidate, replay.incumbent, replay.comparison) == (
        SYNTHETIC_CANDIDATE, SYNTHETIC_INCUMBENT, SYNTHETIC_COMPARISON,
    )




def test_the_stored_inputs_carry_no_machine_local_path():
    for path in SYNTHETIC_INPUTS.iterdir():
        text = path.read_text(encoding="utf-8")
        for marker in ("/Users/", "/home/", "~/", "C:\\"):
            assert marker not in text, f"{path.name} carries {marker!r}"


# ---- above the bar -------------------------------------------------------------------


def test_a_replay_above_the_bar_qualifies(tmp_path):
    result = scored(
        tmp_path,
        [
            spec("g1", "guard", bugs=3, cand=3, claude=2),
            spec("c1", "code", bugs=3, cand=2, claude=1),
            spec("l1", "light", bugs=0, claude=0),
        ],
    )
    assert result.verdict == "qualify"
    assert result.numbers["bugs_found"] == 5 and result.numbers["incumbent_bugs"] == 6
    assert result.reasons[0].endswith("met") and result.reasons[1].endswith("met")


def test_exactly_half_of_the_incumbent_bugs_with_a_guard_tie_qualifies(tmp_path):
    result = scored(tmp_path, at_the_bar())
    assert result.numbers["bugs_found"] * 2 == result.numbers["incumbent_bugs"]
    assert result.numbers["paired_guard_bugs_found"] == result.numbers["comparison_paired_guard_bugs_found"]
    assert result.verdict == "qualify"


# ---- the bar --------------------------------------------------------------------------


def test_below_half_of_the_incumbent_bugs_does_not_qualify_even_when_guard_rows_are_met(tmp_path):
    result = scored(
        tmp_path,
        [
            spec("g1", "guard", bugs=2, cand=1, claude=1),
            spec("c1", "code", bugs=3, cand=1, claude=None),
        ],
    )
    assert result.numbers["bugs_found"] == 2 and result.numbers["incumbent_bugs"] == 5
    assert result.reasons[1].endswith("met")
    assert result.verdict == "not-qualify"
    assert result.reasons[0].endswith("missed")


def test_a_nit_rated_match_is_not_a_found_bug(tmp_path):
    result = scored(
        tmp_path,
        [
            spec("g1", "guard", bugs=1, cand=1, claude=1),
            spec("c1", "code", bugs=5, cand=0, nit_match=2, claude=None),
        ],
    )
    assert result.numbers["bugs_found"] == 1
    assert result.numbers["bugs_found_incl_nit"] == 3
    assert result.verdict == "not-qualify"


def test_a_candidate_worse_than_the_comparison_on_guard_rows_does_not_qualify(tmp_path):
    result = scored(
        tmp_path,
        [
            spec("g1", "guard", bugs=2, cand=0, claude=1),
            spec("c1", "code", bugs=6, cand=6, claude=None),
        ],
    )
    assert result.numbers["bugs_found"] * 2 > result.numbers["incumbent_bugs"]
    assert result.reasons[0].endswith("met")
    assert result.verdict == "not-qualify"
    assert result.reasons[1].endswith("missed")


def test_a_candidate_better_than_the_comparison_on_guard_rows_qualifies(tmp_path):
    result = scored(
        tmp_path,
        [
            spec("g1", "guard", bugs=2, cand=2, claude=0),
            spec("c1", "code", bugs=2, cand=0, claude=None),
        ],
    )
    assert result.verdict == "qualify"


def test_guard_rows_the_comparison_did_not_review_are_not_counted_against_it(tmp_path):
    # The candidate finds 2 BUGs on g_unseen, which the comparison never saw.
    # On g_seen, the only guard round both reviewed, the comparison finds 1 and
    # the candidate 0: worse, whatever the candidate did elsewhere.
    result = scored(
        tmp_path,
        [
            spec("g_unseen", "guard", bugs=4, cand=2, claude=None),
            spec("g_seen", "guard", bugs=1, cand=0, claude=1),
            spec("c1", "code", bugs=3, cand=3, claude=None),
        ],
    )
    n = result.numbers
    assert n["bugs_found"] * 2 >= n["incumbent_bugs"]
    assert (n["paired_guard_incumbent_bugs"], n["paired_guard_bugs_found"]) == (1, 0)
    assert n["comparison_paired_guard_bugs_found"] == 1
    assert n["guard_bugs_found"] == 2 and n["guard_incumbent_bugs"] == 5
    assert result.verdict == "not-qualify"


def test_only_guard_rounds_enter_the_guard_comparison(tmp_path):
    # The comparison finds more on a code round than the candidate does, which
    # must not matter: the second condition is about guard rows only.
    result = scored(
        tmp_path,
        [
            spec("g1", "guard", bugs=2, cand=1, claude=1),
            spec("c1", "code", bugs=2, cand=2, claude=2),
            spec("c2", "code", bugs=2, cand=1, claude=2),
        ],
    )
    assert result.verdict == "qualify"
    assert result.numbers["paired_guard_incumbent_bugs"] == 2


# ---- the counts ------------------------------------------------------------------------


def test_false_positives_are_unmatched_bug_claims_only(tmp_path):
    result = scored(
        tmp_path,
        [
            spec("g1", "guard", bugs=1, cand=1, claude=1),
            spec("c1", "code", bugs=1, cand=1, fp=2, inc_nits=2, bug_on_nit=2, cand_nits=3, claude=None),
        ],
    )
    n = result.numbers
    # Claims: g1 G1; c1 G1, F1, F2, H1, H2. H1 and H2 match incumbent NITs.
    assert n["bug_claims"] == 6
    assert n["false_positives"] == 2
    # A BUG claim on an incumbent NIT is not a found BUG.
    assert n["bugs_found"] == 2


def test_an_approval_with_findings_counts_as_an_approval(tmp_path):
    result = scored(
        tmp_path,
        [
            spec("g1", "guard", bugs=2, cand=1, claude=1),
            spec("a1", "code", bugs=0, inc_verdict="APPROVE", cand_verdict="APPROVE_WITH_FINDINGS", claude=None),
            spec("a2", "code", bugs=0, inc_verdict="APPROVE_WITH_FINDINGS", cand_verdict="APPROVE", claude=None),
            spec("r1", "code", bugs=1, cand=1, inc_verdict="REQUEST_CHANGES", cand_verdict="APPROVE", claude=None),
        ],
    )
    n = result.numbers
    assert (n["rounds"], n["verdict_agreed"]) == (4, 3)
    assert (n["rejected_rounds"], n["rejected_flagged"]) == (2, 1)


def test_comparison_agreement_covers_only_the_rounds_it_reviewed(tmp_path):
    result = scored(
        tmp_path,
        [
            spec("g1", "guard", bugs=2, cand=1, claude=1),
            spec("c1", "code", bugs=1, cand=1, claude=0, claude_verdict="APPROVE"),
            spec("c2", "code", bugs=1, cand=1, claude=None),
        ],
    )
    n = result.numbers
    assert (n["comparison_rounds"], n["comparison_verdict_agreed"]) == (2, 1)
    assert n["comparison_incumbent_bugs"] == 3 and n["comparison_bugs_found"] == 1
    assert n["comparison_verdict_agreement"] == 0.5
    assert (n["rejected_flagged"], n["guard_rejected_flagged"]) == (3, 1)


def test_one_incumbent_bug_matched_twice_counts_once(tmp_path):
    replay, hits = build([spec("g1", "guard", bugs=1, cand=2, claude=1)])
    hits["candidate"] = [hit_entry(("g1", "S1", "G1")), hit_entry(("g1", "S1", "G2"))]
    result = model_card.score(model_card.load_replay(write_inputs(tmp_path / "in", replay, hits)))
    assert result.numbers["bugs_found"] == 1 and result.numbers["false_positives"] == 0


# ---- no denominator, no score ------------------------------------------------------------


def refused(tmp_path, specs, *names):
    replay, hits = build(specs)
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.score(model_card.load_replay(write_inputs(tmp_path / "in", replay, hits)))
    message = str(caught.value)
    for name in names:
        assert name in message, f"the refusal must name {name!r}: {message}"


def test_a_replay_with_no_incumbent_bug_is_refused_not_scored_as_zero(tmp_path):
    refused(tmp_path, [spec("g1", "guard", bugs=0, claude=0)], "no BUG in any stored round")


def test_a_replay_with_no_guard_bug_is_refused(tmp_path):
    refused(tmp_path, [spec("c1", "code", bugs=2, cand=2, claude=2)], "guard recall")


def test_a_replay_the_comparison_never_reviewed_is_refused(tmp_path):
    refused(tmp_path, [spec("g1", "guard", bugs=2, cand=2, claude=None)], "comparison reviewer reviewed no round")


def test_guard_bugs_only_in_rounds_the_comparison_skipped_are_refused(tmp_path):
    refused(
        tmp_path,
        [spec("g1", "guard", bugs=2, cand=2, claude=None), spec("c1", "code", bugs=1, cand=1, claude=1)],
        "guard-row comparison",
    )


# ---- malformed input is refused by name ----------------------------------------------------


def base_inputs():
    return build(
        [
            spec("g1", "guard", bugs=2, cand=1, claude=1),
            spec("c1", "code", bugs=2, cand=1, claude=None),
        ]
    )


def set_in(path, value):
    def mutate(replay, hits):
        target = {"replay": replay, "hits": hits}[path[0]]
        for step in path[1:-1]:
            target = target[step]
        target[path[-1]] = value

    return mutate


def delete_in(path):
    def mutate(replay, hits):
        target = {"replay": replay, "hits": hits}[path[0]]
        for step in path[1:-1]:
            target = target[step]
        del target[path[-1]]

    return mutate


def append_in(path, value):
    def mutate(replay, hits):
        target = {"replay": replay, "hits": hits}[path[0]]
        for step in path[1:]:
            target = target[step]
        target.append(value)

    return mutate


def duplicate_round(replay, hits):
    replay["rounds"].append(copy.deepcopy(replay["rounds"][0]))


MALFORMED = {
    "unsupported replay version": (set_in(("replay", "version"), 2), ["replay.json", "version"]),
    "unsupported hits version": (set_in(("hits", "version"), 9), ["hits.json", "version"]),
    "unknown top-level field": (set_in(("replay", "extra"), 1), ["extra"]),
    "missing job": (delete_in(("replay", "job")), ["job"]),
    "same model twice": (set_in(("replay", "comparison"), CANDIDATE), ["three different models"]),
    "card date not ISO": (set_in(("replay", "card", "as_of"), "12 Oct"), ["card.as_of", "ISO date"]),
    "no rounds": (set_in(("replay", "rounds"), []), ["rounds", "nothing to score"]),
    "duplicate round": (duplicate_round, ["'g1'", "twice"]),
    "unknown class": (set_in(("replay", "rounds", 0, "class"), "hard"), ["'g1'", "class", "'hard'"]),
    "unknown verdict": (
        set_in(("replay", "rounds", 0, "candidate", "verdict"), "LGTM"),
        ["'g1'", "candidate.verdict", "'LGTM'"],
    ),
    "unknown severity": (
        set_in(("replay", "rounds", 0, "incumbent", "findings", 0, "severity"), "MAJOR"),
        ["incumbent.findings[0].severity", "'MAJOR'"],
    ),
    "empty finding summary": (
        set_in(("replay", "rounds", 0, "candidate", "findings", 0, "summary"), ""),
        ["candidate.findings[0].summary"],
    ),
    "duplicate finding id": (
        append_in(("replay", "rounds", 0, "incumbent", "findings"), finding("S1")),
        ["'S1'", "twice"],
    ),
    "round without a comparison field": (delete_in(("replay", "rounds", 0, "comparison")), ["comparison"]),
    "hit on an unknown round": (set_in(("hits", "candidate", 0, "round"), "zz"), ["'zz'", "not a round"]),
    "hit on an unknown incumbent finding": (
        set_in(("hits", "candidate", 0, "incumbent"), "S9"),
        ["'S9'", "not an incumbent finding"],
    ),
    "hit on an unknown candidate finding": (
        set_in(("hits", "candidate", 0, "finding"), "G9"),
        ["'G9'", "not a candidate finding"],
    ),
    "comparison hit on a round it skipped": (
        append_in(("hits", "comparison"), hit_entry(("c1", "S1", "C1"))),
        ["comparison reviewer did not review", "'c1'"],
    ),
    "repeated hit": (
        append_in(("hits", "candidate"), hit_entry(("g1", "S1", "G1"))),
        ["repeats"],
    ),
    "hit with no basis": (delete_in(("hits", "candidate", 0, "basis")), ["basis"]),
    "hits field not an array": (set_in(("hits", "candidate"), {}), ["hits.json candidate", "array"]),
}


@pytest.mark.parametrize("case", sorted(MALFORMED))
def test_malformed_input_is_refused_by_name(tmp_path, case):
    mutate, names = MALFORMED[case]
    replay, hits = base_inputs()
    mutate(replay, hits)
    directory = write_inputs(tmp_path / "in", replay, hits)
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.load_replay(directory)
    message = str(caught.value)
    for name in names:
        assert name in message, f"the refusal must name {name!r}: {message}"


@pytest.mark.parametrize("verdict", [["APPROVE"], {"verdict": "APPROVE"}], ids=["array", "object"])
def test_a_verdict_that_is_not_a_string_is_refused_by_name_not_with_a_traceback(tmp_path, verdict):
    replay, hits = base_inputs()
    replay["rounds"][0]["candidate"]["verdict"] = verdict
    directory = write_inputs(tmp_path / "in", replay, hits)
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.load_replay(directory)
    assert "candidate.verdict" in str(caught.value) and "must be a non-empty string" in str(caught.value)


# Every field the parser reads as text, as a path into the two input files.
TEXT_FIELDS = {
    "replay candidate": (("replay", "candidate"), "replay.json.candidate"),
    "replay incumbent": (("replay", "incumbent"), "replay.json.incumbent"),
    "replay comparison": (("replay", "comparison"), "replay.json.comparison"),
    "replay job": (("replay", "job"), "replay.json.job"),
    "card id": (("replay", "card", "id"), "card.id"),
    "card as_of": (("replay", "card", "as_of"), "card.as_of"),
    "card source": (("replay", "card", "source"), "card.source"),
    "round id": (("replay", "rounds", 0, "id"), "rounds[0].id"),
    "finding id": (("replay", "rounds", 0, "candidate", "findings", 0, "id"), "candidate.findings[0].id"),
    "round class": (("replay", "rounds", 0, "class"), "class"),
    "review verdict": (("replay", "rounds", 0, "candidate", "verdict"), "candidate.verdict"),
    "finding severity": (("replay", "rounds", 0, "candidate", "findings", 0, "severity"), "candidate.findings[0].severity"),
    "finding summary": (("replay", "rounds", 0, "candidate", "findings", 0, "summary"), "candidate.findings[0].summary"),
    "finding location": (("replay", "rounds", 0, "candidate", "findings", 0, "location"), "candidate.findings[0].location"),
    "hit round": (("hits", "candidate", 0, "round"), "hits.json candidate[0].round"),
    "hit incumbent": (("hits", "candidate", 0, "incumbent"), "hits.json candidate[0].incumbent"),
    "hit finding": (("hits", "candidate", 0, "finding"), "hits.json candidate[0].finding"),
    "hit basis": (("hits", "candidate", 0, "basis"), "hits.json candidate[0].basis"),
}


def with_lone_surrogate(tmp_path, path):
    """Input files whose field at `path` is a JSON `\\ud800` escape: json.dumps
    writes the escape and json.loads reads back a lone surrogate."""
    replay, hits = base_inputs()
    set_in(path, "x\ud800")(replay, hits)
    return write_inputs(tmp_path / "in", replay, hits)


@pytest.mark.parametrize("case", sorted(TEXT_FIELDS))
def test_a_text_field_that_does_not_encode_as_utf8_is_refused_by_name(tmp_path, case):
    path, name = TEXT_FIELDS[case]
    directory = with_lone_surrogate(tmp_path, path)
    assert "\\ud800" in (directory / path[0]).with_suffix(".json").read_text(encoding="utf-8")
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.load_replay(directory)
    assert name in str(caught.value) and "UTF-8" in str(caught.value)


@pytest.mark.parametrize("filename", ["replay.json", "hits.json"])
def test_a_missing_input_file_is_refused_by_name(tmp_path, filename):
    replay, hits = base_inputs()
    directory = write_inputs(tmp_path / "in", replay, hits)
    (directory / filename).unlink()
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.load_replay(directory)
    assert filename in str(caught.value) and "missing" in str(caught.value)


@pytest.mark.parametrize("filename", ["replay.json", "hits.json"])
def test_an_input_file_that_is_not_json_is_refused_by_name(tmp_path, filename):
    replay, hits = base_inputs()
    directory = write_inputs(tmp_path / "in", replay, hits)
    (directory / filename).write_text("{not json", encoding="utf-8")
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.load_replay(directory)
    assert filename in str(caught.value) and "not valid JSON" in str(caught.value)


def test_an_input_file_that_is_not_an_object_is_refused_by_name(tmp_path):
    replay, hits = base_inputs()
    directory = write_inputs(tmp_path / "in", replay, hits)
    (directory / "hits.json").write_text("[]", encoding="utf-8")
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.load_replay(directory)
    assert "hits.json" in str(caught.value) and "JSON object" in str(caught.value)


def test_a_missing_directory_is_refused_not_scored(tmp_path):
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.load_replay(tmp_path / "nowhere")
    assert "replay.json" in str(caught.value)


# ---- the write --------------------------------------------------------------------------------


def scratch_seed(tmp_path):
    path = tmp_path / "registry" / "model-registry.json"
    path.parent.mkdir()
    document = json.loads(SEED.read_text())
    replay = model_card.load_replay(SYNTHETIC_INPUTS)
    document["models"] = [{
        "id": SYNTHETIC_CANDIDATE, "family": "invented", "provider": "invented",
        "billing": "quota",
        "data_use": {"decision": None, "source": "test", "as_of": "2026-10-23"},
        "jobs": {"review": {"status": "failed", "as_of": replay.as_of, "card": replay.card_id}},
        "cards": [model_card.card_for(replay, model_card.score(replay))],
    }]
    path.write_text(model_card.dump_registry(document), encoding="utf-8")
    return path


def test_dumping_the_shipped_seed_reproduces_it_byte_for_byte():
    text = SEED.read_text(encoding="utf-8")
    assert model_card.dump_registry(json.loads(text)) == text


def test_scoring_synthetic_under_a_new_card_id_appends_the_card_and_keeps_the_failed_status(tmp_path, job_ids, synthetic):
    replay, result = synthetic
    rescored = dataclasses.replace(replay, card_id="synthetic-rescored")
    registry = scratch_seed(tmp_path)
    before = json.loads(registry.read_text(encoding="utf-8"))
    model_card.write_card(registry, rescored, result, job_ids=job_ids)

    after = json.loads(registry.read_text(encoding="utf-8"))
    record = next(m for m in after["models"] if m["id"] == SYNTHETIC_CANDIDATE)
    old = next(m for m in before["models"] if m["id"] == SYNTHETIC_CANDIDATE)
    assert record["cards"][:-1] == old["cards"]
    assert record["cards"][-1] == model_card.card_for(rescored, result)
    assert record["jobs"]["review"] == {"status": "failed", "as_of": replay.as_of, "card": "synthetic-rescored"}

    # Nothing else in the registry moved: put the old cards and job back and compare.
    record["cards"] = old["cards"]
    record["jobs"]["review"] = old["jobs"]["review"]
    assert after == before


def test_a_card_id_already_in_the_record_is_refused_by_name_and_the_file_is_unchanged(tmp_path, job_ids, synthetic):
    replay, result = synthetic
    registry = scratch_seed(tmp_path)
    original = registry.read_bytes()
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.write_card(registry, replay, result, job_ids=job_ids)
    assert replay.card_id in str(caught.value)
    assert "already holds a card" in str(caught.value) and "a stored card is never replaced" in str(caught.value)
    assert registry.read_bytes() == original
    assert [p.name for p in registry.parent.iterdir()] == ["model-registry.json"]


def test_a_write_keeps_the_registry_file_permission_bits(tmp_path, job_ids, synthetic):
    replay, result = synthetic
    registry = scratch_seed(tmp_path)
    registry.chmod(0o644)
    model_card.write_card(registry, dataclasses.replace(replay, card_id="synthetic-rescored"), result, job_ids=job_ids)
    assert stat.S_IMODE(registry.stat().st_mode) == 0o644


def seed_with_candidate(tmp_path, jobs):
    registry = scratch_seed(tmp_path)
    document = json.loads(registry.read_text(encoding="utf-8"))
    document["models"].append(
        {
            "id": CANDIDATE,
            "family": "fam",
            "provider": "new",
            "billing": "quota",
            "data_use": {"decision": None, "source": "unscreened", "as_of": "2026-10-20"},
            "jobs": jobs,
            "cards": [],
        }
    )
    registry.write_text(model_card.dump_registry(document), encoding="utf-8")
    return registry


def test_a_qualifying_card_on_a_gating_job_writes_report_only_and_the_pick_still_drops_it(tmp_path, job_ids):
    registry = scratch_seed(tmp_path)
    document = json.loads(registry.read_text(encoding="utf-8"))
    document["models"].append(
        {
            "id": CANDIDATE,
            "family": "fam",
            "provider": "new",
            "billing": "quota",
            "data_use": {"decision": None, "source": "unscreened", "as_of": "2026-10-20"},
            "jobs": {},
            "cards": [],
        }
    )
    registry.write_text(model_card.dump_registry(document), encoding="utf-8")
    replay, hits = build(at_the_bar())
    loaded = model_card.load_replay(write_inputs(tmp_path / "in", replay, hits))
    result = model_card.score(loaded)

    model_card.write_card(registry, loaded, result, job_ids=job_ids)

    reloaded = model_card.model_registry.validate_document(
        json.loads(registry.read_text(encoding="utf-8")), job_ids=job_ids
    )
    assert reloaded.records_by_id[CANDIDATE].jobs["review"].status == "report-only"
    assert reloaded.records_by_id[CANDIDATE].jobs["review"].card == "card-one"
    assert "review" in reloaded.gating_jobs
    kept, dropped = model_card.model_registry.qualification_filter(reloaded, "review", [CANDIDATE])
    assert kept == () and dropped == ((CANDIDATE, "report-only"),)
    written = next(m for m in json.loads(registry.read_text(encoding="utf-8"))["models"] if m["id"] == CANDIDATE)
    assert written["cards"][0]["bug_recall"] == 0.5 and written["cards"][0]["job"] == "review"


def test_a_qualifying_card_on_a_job_already_qualified_leaves_it_qualified(tmp_path, job_ids):
    registry = seed_with_candidate(
        tmp_path, {"review": {"status": "qualified", "as_of": "2026-10-01", "card": "old-card"}}
    )
    replay, hits = build(at_the_bar())
    loaded = model_card.load_replay(write_inputs(tmp_path / "in", replay, hits))
    result = model_card.score(loaded)
    assert result.verdict == "qualify"
    document = json.loads(registry.read_text(encoding="utf-8"))
    document["models"][-1]["cards"].append({**model_card.card_for(loaded, result), "id": "old-card"})
    registry.write_text(model_card.dump_registry(document), encoding="utf-8")

    model_card.write_card(registry, loaded, result, job_ids=job_ids)

    written = next(m for m in json.loads(registry.read_text(encoding="utf-8"))["models"] if m["id"] == CANDIDATE)
    assert written["jobs"]["review"] == {"status": "qualified", "as_of": "2026-10-01", "card": "old-card"}
    assert written["cards"][-1]["id"] == "card-one"


def test_a_not_qualifying_card_on_a_job_already_qualified_leaves_it_qualified_and_writes_the_card(tmp_path, job_ids):
    registry = seed_with_candidate(
        tmp_path, {"review": {"status": "qualified", "as_of": "2026-10-01", "card": "old-card"}}
    )
    replay, hits = build(
        [
            spec("g1", "guard", bugs=2, cand=1, claude=1),
            spec("c1", "code", bugs=3, cand=1, claude=None),
        ]
    )
    loaded = model_card.load_replay(write_inputs(tmp_path / "in", replay, hits))
    result = model_card.score(loaded)
    assert result.verdict == "not-qualify"
    document = json.loads(registry.read_text(encoding="utf-8"))
    document["models"][-1]["cards"].append({**model_card.card_for(loaded, result), "id": "old-card"})
    registry.write_text(model_card.dump_registry(document), encoding="utf-8")

    model_card.write_card(registry, loaded, result, job_ids=job_ids)

    written = next(m for m in json.loads(registry.read_text(encoding="utf-8"))["models"] if m["id"] == CANDIDATE)
    assert written["jobs"]["review"] == {"status": "qualified", "as_of": "2026-10-01", "card": "old-card"}
    assert written["cards"][-1]["id"] == "card-one" and written["cards"][-1]["bug_recall"] == 0.4
    assert len(written["cards"]) == 2


def test_a_card_is_written_into_an_overlay_validated_over_the_seed(tmp_path, job_ids):
    overlay = tmp_path / "overlay.json"
    overlay.write_text(
        json.dumps(
            {
                "version": 1,
                "models": [
                    {
                        "id": CANDIDATE,
                        "family": "fam",
                        "provider": "new",
                        "billing": "quota",
                        "data_use": {"decision": None, "source": "unscreened", "as_of": "2026-10-20"},
                        "jobs": {},
                        "cards": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    replay, hits = build(at_the_bar())
    loaded = model_card.load_replay(write_inputs(tmp_path / "in", replay, hits))
    model_card.write_card(overlay, loaded, model_card.score(loaded), job_ids=job_ids)
    written = json.loads(overlay.read_text(encoding="utf-8"))
    assert "gating_jobs" not in written
    assert written["models"][0]["jobs"]["review"]["status"] == "report-only"


def test_a_record_that_is_not_there_is_refused_and_the_file_is_untouched(tmp_path, job_ids):
    registry = scratch_seed(tmp_path)
    original = registry.read_bytes()
    replay, hits = build(at_the_bar())
    loaded = model_card.load_replay(write_inputs(tmp_path / "in", replay, hits))
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.write_card(registry, loaded, model_card.score(loaded), job_ids=job_ids)
    assert CANDIDATE in str(caught.value) and "no record" in str(caught.value)
    assert registry.read_bytes() == original
    assert [p.name for p in registry.parent.iterdir()] == ["model-registry.json"]


def test_a_result_the_registry_refuses_is_not_written(tmp_path, job_ids, synthetic):
    replay, result = synthetic
    registry = scratch_seed(tmp_path)
    original = registry.read_bytes()
    karaoke = dataclasses.replace(replay, job="karaoke", card_id="synthetic-rescored")
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.write_card(registry, karaoke, result, job_ids=job_ids)
    assert "karaoke" in str(caught.value) and "refuse" in str(caught.value)
    assert registry.read_bytes() == original
    assert [p.name for p in registry.parent.iterdir()] == ["model-registry.json"]


def test_a_card_id_that_does_not_encode_as_utf8_is_refused_and_the_registry_is_unchanged(tmp_path, job_ids):
    registry = scratch_seed(tmp_path)
    original = registry.read_bytes()
    replay, hits = build(at_the_bar(), job="review")
    replay["candidate"] = SYNTHETIC_CANDIDATE
    replay["card"]["id"] = "synthetic-\ud800"
    directory = write_inputs(tmp_path / "in", replay, hits)
    with pytest.raises(model_card.ModelCardError) as caught:
        loaded = model_card.load_replay(directory)
        model_card.write_card(registry, loaded, model_card.score(loaded), job_ids=job_ids)
    assert "card.id" in str(caught.value) and "UTF-8" in str(caught.value)
    assert registry.read_bytes() == original
    assert [p.name for p in registry.parent.iterdir()] == ["model-registry.json"]


def test_a_successful_write_leaves_no_temporary_file(tmp_path, job_ids, synthetic):
    replay, result = synthetic
    registry = scratch_seed(tmp_path)
    model_card.write_card(registry, dataclasses.replace(replay, card_id="synthetic-rescored"), result, job_ids=job_ids)
    assert [p.name for p in registry.parent.iterdir()] == ["model-registry.json"]


def test_a_missing_registry_file_is_refused_by_name(tmp_path, job_ids, synthetic):
    replay, result = synthetic
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.write_card(tmp_path / "absent.json", replay, result, job_ids=job_ids)
    assert "absent.json" in str(caught.value)


# ---- the command line --------------------------------------------------------------------------


@pytest.fixture
def scratch_home(tmp_path, monkeypatch, registry_baseline):
    """Keep command-line pool configuration in the scratch home."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(registry_baseline.parent.parent))


def test_the_command_line_prints_the_verdict_and_writes_nothing_without_a_registry(capsys):
    code = model_card.main([str(SYNTHETIC_INPUTS)])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["verdict"] == "not-qualify" and out["written"] is False
    assert out["card"]["bugs_found"] == 2 and out["card"]["incumbent_bugs"] == 6


def test_the_command_line_writes_into_the_named_registry(tmp_path, capsys, scratch_home):
    registry = scratch_seed(tmp_path)
    # The seed already holds the stored card's id, which a write refuses to replace.
    inputs = tmp_path / "rescored"
    inputs.mkdir()
    for name in ("replay.json", "hits.json"):
        (inputs / name).write_bytes((SYNTHETIC_INPUTS / name).read_bytes())
    stored = json.loads((inputs / "replay.json").read_text(encoding="utf-8"))
    stored["card"]["id"] = "synthetic-rescored"
    (inputs / "replay.json").write_text(json.dumps(stored), encoding="utf-8")
    code = model_card.main([str(inputs), "--registry", str(registry)])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["written"] is True
    after = json.loads(registry.read_text(encoding="utf-8"))
    record = next(m for m in after["models"] if m["id"] == SYNTHETIC_CANDIDATE)
    assert next(c for c in record["cards"] if c["id"] == out["card"]["id"]) == out["card"]


def test_the_command_line_refuses_a_malformed_input_by_name(tmp_path, capsys):
    replay, hits = base_inputs()
    directory = write_inputs(tmp_path / "in", replay, hits)
    (directory / "hits.json").unlink()
    code = model_card.main([str(directory)])
    captured = capsys.readouterr()
    assert code == 1 and captured.out == ""
    assert "hits.json" in captured.err


def test_whole_document_loads_baseline_and_overlay_replaces_it(registry_baseline, job_ids):
    baseline = json.loads(registry_baseline.read_text())
    changed = copy.deepcopy(baseline["models"][0])
    changed["jobs"] = {}
    overlay = {"version": 1, "models": [changed]}
    whole = model_card.whole_document(overlay, job_ids=job_ids)
    assert whole["models"] == [changed, *baseline["models"][1:]], "model_card must read baseline records"
    assert whole["gating_jobs"] == json.loads(SEED.read_text())["gating_jobs"]


@pytest.mark.parametrize("bad", ["absent", "json", "schema", "directory", "dangling", "policy"])
def test_model_card_refuses_bad_baseline_without_writing(tmp_path, monkeypatch, job_ids, bad):
    xdg = tmp_path / "bad-xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    baseline = xdg / "harness-core" / "model-registry-defaults.json"
    baseline.parent.mkdir(parents=True)
    if bad == "json":
        baseline.write_text("{")
    elif bad == "schema":
        baseline.write_text('{"version":999,"models":[]}')
    elif bad == "directory":
        baseline.mkdir()
    elif bad == "dangling":
        baseline.symlink_to(baseline.with_name("absent.json"))
    elif bad == "policy":
        baseline.write_text('{"version":1,"gating_jobs":[],"models":[]}')
    target = tmp_path / "overlay.json"
    target.write_text('{"version":1,"models":[]}')
    original = target.read_bytes()
    with pytest.raises(model_card.ModelCardError) as caught:
        model_card.write_document(target, {"version": 1, "models": []}, job_ids=job_ids)
    assert str(baseline) in str(caught.value), "model_card must name the failed baseline"
    assert target.read_bytes() == original


def test_command_line_can_write_card_into_named_baseline(tmp_path, capsys, registry_baseline):
    full = json.loads(scratch_seed(tmp_path).read_text())
    del full["gating_jobs"]
    registry_baseline.write_text(json.dumps(full))
    inputs = tmp_path / "rescored-baseline"
    replay = json.loads((SYNTHETIC_INPUTS / "replay.json").read_text())
    replay["card"]["id"] = "new-baseline-card"
    hits = json.loads((SYNTHETIC_INPUTS / "hits.json").read_text())
    write_inputs(inputs, replay, hits)
    code = model_card.main([str(inputs), "--registry", str(registry_baseline)])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    output = json.loads(captured.out)
    written = json.loads(registry_baseline.read_text())
    assert "gating_jobs" not in written
    assert written["models"][0]["cards"][-1] == output["card"]
    assert written["models"][0]["jobs"]["review"]["status"] == "failed"


def test_baseline_record_does_not_allow_writing_into_an_overlay_without_that_record(
    tmp_path, registry_baseline, job_ids
):
    baseline = json.loads(scratch_seed(tmp_path).read_text())
    del baseline["gating_jobs"]
    registry_baseline.write_text(json.dumps(baseline))
    overlay = tmp_path / "empty-overlay.json"
    overlay.write_text('{"version":1,"models":[]}')
    original = overlay.read_bytes()
    replay = model_card.load_replay(SYNTHETIC_INPUTS)
    with pytest.raises(model_card.ModelCardError, match="no record"):
        model_card.write_card(overlay, replay, model_card.score(replay), job_ids=job_ids)
    assert overlay.read_bytes() == original
