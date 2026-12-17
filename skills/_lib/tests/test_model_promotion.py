"""The promotion and demotion flow (skills/_lib/model_promotion.py).

A card the scorer wrote is a recommendation. These tests pin who turns it into a
grant: a clear card on a non-gating job flips with no ask; on a gating job it
writes nothing and returns one banner item, and only the recorded `Ratify`
answer flips it; a measured miss steps the job down by itself. Every refusal
leaves the registry file byte for byte as it was.

Every test reads the stored overlay fixture or scratch copies of it.
"""

import importlib.util
import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("registry_baseline")

TESTS_DIR = Path(__file__).resolve().parent
LIB_DIR = TESTS_DIR.parent
GUARD = LIB_DIR.parents[1] / "scripts" / "model-selection.sh"
MODEL_PROMOTION_PY = LIB_DIR / "model_promotion.py"
POOL_CONFIG_PY = LIB_DIR / "pool_config.py"
OVERLAY = TESTS_DIR / "fixtures" / "model_promotion" / "overlay.json"

CLEAR = "new/clear"
FAILED = "new/failed"
OTHER = "new/other"
QUALIFIED = "new/qualified"
DAY = "2026-10-21"
ANSWERED = "2026-10-22"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


promotion = load("model_promotion_under_test", MODEL_PROMOTION_PY)
pool_config = load("pool_config_for_model_promotion_tests", POOL_CONFIG_PY)


@pytest.fixture
def job_ids(tmp_path):
    scratch = tmp_path / "shipped-only.json"
    scratch.write_text(json.dumps({"version": 1}), encoding="utf-8")
    config = pool_config.load_pool_config(str(scratch), model_selection_guard=GUARD)
    return promotion.model_registry.job_ids_and_pools(config)[0]


@pytest.fixture
def scratch_home(tmp_path, monkeypatch, registry_baseline):
    """Keep command-line pool configuration in the scratch home."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(registry_baseline.parent.parent))


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "registry" / "overlay.json"
    path.parent.mkdir()
    path.write_bytes(OVERLAY.read_bytes())
    path.chmod(0o644)
    return path


def record_of(path, model_id):
    document = json.loads(path.read_text(encoding="utf-8"))
    return next(m for m in document["models"] if m["id"] == model_id)


def answer(label, candidate, job, card, day=ANSWERED):
    return promotion.election_record(label, candidate, job, card, day)


def refused(call, *needles):
    with pytest.raises(promotion.PromotionError) as caught:
        call()
    for needle in needles:
        assert needle in str(caught.value), str(caught.value)


def untouched(path, original):
    assert path.read_bytes() == original
    assert [p.name for p in path.parent.iterdir()] == [path.name]


# ---- promote: a clear card on a non-gating job ----------------------------------------------------


def test_a_clear_card_on_a_non_gating_job_flips_to_qualified_naming_the_card_with_no_banner_item(registry, job_ids):
    result = promotion.promote(registry, CLEAR, "c-build", job_ids=job_ids, today=DAY)

    assert result["result"] == "qualified" and result["written"] is True
    assert "item" not in result
    record = record_of(registry, CLEAR)
    assert record["jobs"]["mechanical_build"] == {"status": "qualified", "as_of": DAY, "card": "c-build"}
    # Nothing else moved: the gating job and the cards stay as they were.
    original = json.loads(OVERLAY.read_text(encoding="utf-8"))
    old = next(m for m in original["models"] if m["id"] == CLEAR)
    assert record["jobs"]["review"] == old["jobs"]["review"]
    assert record["cards"] == old["cards"]


def test_the_pick_keeps_a_promoted_non_gating_job_and_still_drops_a_gating_one(registry, job_ids):
    promotion.promote(registry, CLEAR, "c-build", job_ids=job_ids, today=DAY)
    model_registry = promotion.model_registry
    loaded = model_registry.load_model_registry(registry, job_ids=job_ids)
    assert model_registry.qualification_filter(loaded, "mechanical_build", [CLEAR])[0] == (CLEAR,)
    assert model_registry.qualification_filter(loaded, "review", [CLEAR])[0] == ()


# ---- promote: a clear card on a gating job --------------------------------------------------------


def test_a_clear_card_on_a_gating_job_writes_nothing_and_returns_one_banner_item(registry, job_ids):
    original = registry.read_bytes()

    result = promotion.promote(registry, CLEAR, "c-review", job_ids=job_ids, today=DAY)

    untouched(registry, original)
    assert result["result"] == "banner" and result["written"] is False
    item = result["item"]
    assert (item["candidate"], item["job"], item["card"]) == (CLEAR, "review", "c-review")
    assert item["recommendation"] == "qualify"
    assert item["numbers"] == {"incumbent_bugs": 10, "bugs_found": 6, "bug_recall": 0.6, "false_positives": 1}
    assert item["question"] == "Qualify new/clear for the gating job review on card c-review?"
    assert [o["label"] for o in item["options"]] == ["Ratify", "Hold"]
    assert all(o["description"].strip() for o in item["options"])
    assert item["default_if_unanswered"] == "Hold"


def test_the_banner_item_carries_the_five_election_fields_for_each_option(registry, job_ids):
    item = promotion.promote(registry, CLEAR, "c-review", job_ids=job_ids, today=DAY)["item"]

    assert sorted(item["elections"]) == ["Hold", "Ratify"]
    for label, other in (("Ratify", "Hold"), ("Hold", "Ratify")):
        election = item["elections"][label]
        assert election["elected_label"] == label
        assert election["description"].strip()
        assert election["question"] == item["question"]
        assert election["date"] == DAY
        assert election["rejected"] == [other]
        # The shared parser reads the record back as the same five fields.
        parsed = promotion._election_record.parse_structured_election(election["record"])
        assert parsed is not None
        assert parsed["instrument"] == "AskUserQuestion"
        assert parsed["elected_label"] == label
        assert parsed["elected_description"] == election["description"]
        assert parsed["question"] == election["question"]
        assert parsed["date"] == DAY
        assert parsed["rejected_labels"] == [other]



def test_the_election_class_is_one_however_the_parser_is_loaded():
    other = load("election_record_loaded_beside_promotion", LIB_DIR / "election_record.py")
    assert promotion._election_record.OriginMalformed is other.OriginMalformed

# ---- promote: a card that is not clear -------------------------------------------------------------


@pytest.mark.parametrize(
    "candidate, card, named, needle",
    [
        (FAILED, "c-failed", "c-failed", "not clear"),
        (OTHER, "c-new", "c-new", "not clear"),
        (QUALIFIED, "c-q-review", "c-q-review", "not clear"),
        (CLEAR, "c-nowhere", "c-nowhere", "holds no card"),
        ("new/nowhere", "c-review", "new/nowhere", "no record"),
    ],
)
def test_a_card_that_is_not_clear_is_refused_by_name_and_nothing_is_written(
    registry, job_ids, candidate, card, named, needle
):
    original = registry.read_bytes()
    refused(lambda: promotion.promote(registry, candidate, card, job_ids=job_ids, today=DAY), named, needle)
    untouched(registry, original)


def test_a_measured_miss_card_is_never_clear(registry, job_ids):
    promotion.demote(registry, QUALIFIED, "review", "EO99", DAY, "missed a guard BUG", job_ids=job_ids)
    assert record_of(registry, QUALIFIED)["jobs"]["review"]["status"] == "report-only"
    original = registry.read_bytes()
    refused(lambda: promotion.promote(registry, QUALIFIED, "miss-EO99", job_ids=job_ids, today=DAY), "measured miss")
    untouched(registry, original)


# ---- ratify ----------------------------------------------------------------------------------------


def test_a_well_formed_ratify_record_flips_the_gating_job_naming_the_card(registry, job_ids):
    record = answer("Ratify", CLEAR, "review", "c-review")

    result = promotion.ratify(registry, CLEAR, "c-review", record, job_ids=job_ids)

    assert result["result"] == "qualified" and result["written"] is True
    assert record_of(registry, CLEAR)["jobs"]["review"] == {
        "status": "qualified", "as_of": ANSWERED, "card": "c-review",
    }


def test_ratify_without_event_importer_tree(tmp_path, registry, job_ids):
    lib = tmp_path / "skills" / "_lib"
    lib.mkdir(parents=True)
    for filename in (
        "model_promotion.py", "model_card.py", "model_registry.py",
        "overrides.py", "model-registry.json", "election_record.py",
    ):
        shutil.copyfile(LIB_DIR / filename, lib / filename)
    assert not (lib / "sot_events").exists()
    assert not (lib / "origin_grammar.py").exists()
    isolated = load("isolated_model_promotion", lib / "model_promotion.py")
    record = answer("Ratify", CLEAR, "review", "c-review")

    result = isolated.ratify(registry, CLEAR, "c-review", record, job_ids=job_ids)

    assert result["result"] == "qualified" and result["written"] is True
    assert record_of(registry, CLEAR)["jobs"]["review"] == {
        "status": "qualified", "as_of": ANSWERED, "card": "c-review",
    }


def test_the_record_the_banner_item_carries_is_accepted_as_the_answer(registry, job_ids):
    item = promotion.promote(registry, CLEAR, "c-review", job_ids=job_ids, today=DAY)["item"]
    promotion.ratify(registry, CLEAR, "c-review", "ORIGIN: " + item["elections"]["Ratify"]["record"], job_ids=job_ids)
    assert record_of(registry, CLEAR)["jobs"]["review"]["status"] == "qualified"


def test_a_hold_record_leaves_the_registry_byte_for_byte_unchanged(registry, job_ids):
    original = registry.read_bytes()
    result = promotion.ratify(registry, CLEAR, "c-review", answer("Hold", CLEAR, "review", "c-review"), job_ids=job_ids)
    assert result["result"] == "held" and result["written"] is False
    untouched(registry, original)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "yes, ratify it",
        'verbatim "Ratify" (the sitting)',
        'structured-election(AskUserQuestion) — elected "Ratify" · some description · a question',
        'structured-election(AskUserQuestion) — elected "Ratify" · some description · a question · 2026-13-45 · rejected: "Hold"',
        'structured-election(AskUserQuestion) — elected "Ratify" · · a question · 2026-10-22 · rejected: "Hold"',
    ],
)
def test_a_malformed_record_is_refused_and_the_file_is_unchanged(registry, job_ids, text):
    original = registry.read_bytes()
    refused(lambda: promotion.ratify(registry, CLEAR, "c-review", text, job_ids=job_ids), "recorded answer")
    untouched(registry, original)


def test_a_well_formed_record_electing_a_third_label_is_refused_by_name_and_the_file_is_unchanged(registry, job_ids):
    original = registry.read_bytes()
    text = answer("Ratify", CLEAR, "review", "c-review").replace('elected "Ratify"', 'elected "Approve"')
    assert 'elected "Approve"' in text
    refused(lambda: promotion.ratify(registry, CLEAR, "c-review", text, job_ids=job_ids), "'Approve'", "Ratify", "Hold")
    untouched(registry, original)


def test_a_record_from_another_instrument_is_refused(registry, job_ids):
    original = registry.read_bytes()
    text = answer("Ratify", CLEAR, "review", "c-review").replace("(AskUserQuestion)", "(a-chat-reply)")
    refused(lambda: promotion.ratify(registry, CLEAR, "c-review", text, job_ids=job_ids), "AskUserQuestion")
    untouched(registry, original)


@pytest.mark.parametrize(
    "candidate, job, card",
    [
        (OTHER, "review", "c-new"),  # the same job and candidate, a different card
        (CLEAR, "mechanical_build", "c-review"),
        (QUALIFIED, "review", "c-review"),
    ],
)
def test_a_record_for_another_card_job_or_candidate_is_refused_and_the_file_is_unchanged(
    registry, job_ids, candidate, job, card
):
    original = registry.read_bytes()
    text = answer("Ratify", candidate, job, card)
    # The target is c-old on new/other; each record answers a question about something else.
    refused(lambda: promotion.ratify(registry, OTHER, "c-old", text, job_ids=job_ids), "question")
    untouched(registry, original)


def test_a_ratify_for_a_card_that_is_no_longer_clear_is_refused(registry, job_ids):
    promotion.ratify(registry, CLEAR, "c-review", answer("Ratify", CLEAR, "review", "c-review"), job_ids=job_ids)
    original = registry.read_bytes()
    refused(
        lambda: promotion.ratify(registry, CLEAR, "c-review", answer("Ratify", CLEAR, "review", "c-review"), job_ids=job_ids),
        "not clear",
    )
    refused(
        lambda: promotion.ratify(registry, FAILED, "c-failed", answer("Ratify", FAILED, "review", "c-failed"), job_ids=job_ids),
        "not clear",
    )
    untouched(registry, original)


def test_a_non_gating_job_has_no_item_to_answer(registry, job_ids):
    original = registry.read_bytes()
    text = answer("Ratify", CLEAR, "mechanical_build", "c-build")
    refused(lambda: promotion.ratify(registry, CLEAR, "c-build", text, job_ids=job_ids), "not a gating job")
    untouched(registry, original)


# ---- demote ----------------------------------------------------------------------------------------


def test_a_measured_miss_steps_the_job_down_one_step_at_a_time_and_names_the_row(registry, job_ids):
    first = promotion.demote(registry, QUALIFIED, "review", "EO41", "2026-10-24", "missed a guard BUG", job_ids=job_ids)

    assert (first["from"], first["to"]) == ("qualified", "report-only")
    record = record_of(registry, QUALIFIED)
    assert record["jobs"]["review"] == {"status": "report-only", "as_of": "2026-10-24", "card": "miss-EO41"}
    miss = record["cards"][-1]
    assert miss["id"] == "miss-EO41" and miss["job"] == "review"
    assert "EO41" in miss["source"] and "missed a guard BUG" in miss["source"]
    assert [c["id"] for c in record["cards"]] == ["c-q-review", "miss-EO41"]

    second = promotion.demote(registry, QUALIFIED, "review", "EO42", "2026-10-25", "missed again", job_ids=job_ids)

    assert (second["from"], second["to"]) == ("report-only", "failed")
    assert record_of(registry, QUALIFIED)["jobs"]["review"] == {
        "status": "failed", "as_of": "2026-10-25", "card": "miss-EO42",
    }


def test_a_job_already_failed_has_no_step_left_and_is_refused(registry, job_ids):
    original = registry.read_bytes()
    refused(
        lambda: promotion.demote(registry, FAILED, "review", "EO41", DAY, "missed", job_ids=job_ids),
        "nothing to demote", "failed",
    )
    untouched(registry, original)


def test_a_job_the_record_does_not_hold_is_refused(registry, job_ids):
    original = registry.read_bytes()
    refused(
        lambda: promotion.demote(registry, FAILED, "hard_build", "EO41", DAY, "missed", job_ids=job_ids),
        "nothing to demote",
    )
    untouched(registry, original)


def test_a_duplicate_miss_id_is_refused_by_name_and_the_file_is_unchanged(registry, job_ids):
    promotion.demote(registry, QUALIFIED, "review", "EO41", DAY, "missed a guard BUG", job_ids=job_ids)
    original = registry.read_bytes()
    refused(
        lambda: promotion.demote(registry, QUALIFIED, "mechanical_build", "EO41", DAY, "missed too", job_ids=job_ids),
        "miss-EO41", "already holds a card",
    )
    untouched(registry, original)


@pytest.mark.parametrize("row, reason, day", [("two words", "r", DAY), ("", "r", DAY), ("EO41", "  ", DAY), ("EO41", "r", "21-10-2026")])
def test_a_demotion_without_a_plain_row_a_reason_and_a_real_date_is_refused(registry, job_ids, row, reason, day):
    original = registry.read_bytes()
    refused(lambda: promotion.demote(registry, QUALIFIED, "review", row, day, reason, job_ids=job_ids), "")
    untouched(registry, original)


def test_a_non_gating_job_is_demoted_the_same_way_with_no_ask(registry, job_ids):
    result = promotion.demote(registry, QUALIFIED, "mechanical_build", "EO41", DAY, "missed", job_ids=job_ids)
    assert (result["from"], result["to"]) == ("qualified", "report-only")
    assert record_of(registry, QUALIFIED)["jobs"]["mechanical_build"]["card"] == "miss-EO41"


# ---- a registry that is not valid, and ids a record cannot carry ---------------------------------


def rewrite(path, change):
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def drop_card_source(document):
    card = next(c for m in document["models"] if m["id"] == CLEAR for c in m["cards"] if c["id"] == "c-review")
    del card["source"]


def test_a_gating_promote_over_a_schema_invalid_registry_is_refused_by_name_with_no_banner_item(registry, job_ids):
    rewrite(registry, lambda document: document.update(unexpected_key=1))
    original = registry.read_bytes()
    refused(
        lambda: promotion.promote(registry, CLEAR, "c-review", job_ids=job_ids, today=DAY),
        "registry would refuse",
        "unexpected_key",
    )
    untouched(registry, original)


def test_a_card_missing_a_required_field_is_refused_by_name_not_a_key_error(registry, job_ids):
    rewrite(registry, drop_card_source)
    original = registry.read_bytes()
    refused(
        lambda: promotion.promote(registry, CLEAR, "c-review", job_ids=job_ids, today=DAY),
        "registry would refuse",
        "source",
    )
    untouched(registry, original)


def test_a_hold_answer_over_a_card_missing_a_required_field_is_refused_by_name_not_held(registry, job_ids):
    # A Hold writes nothing, so only the up-front validation can refuse it.
    rewrite(registry, drop_card_source)
    original = registry.read_bytes()
    refused(
        lambda: promotion.ratify(registry, CLEAR, "c-review", answer("Hold", CLEAR, "review", "c-review"), job_ids=job_ids),
        "registry would refuse",
        "source",
    )
    untouched(registry, original)


@pytest.mark.parametrize("bad", ["new \u00b7 clear", "new\nclear", "new\rclear", "new/clear\n"])
def test_a_candidate_id_the_record_cannot_carry_is_refused_by_name_with_no_banner_item(registry, job_ids, bad):
    registry.write_text(registry.read_text(encoding="utf-8").replace(CLEAR, json.dumps(bad)[1:-1]), encoding="utf-8")
    original = registry.read_bytes()
    refused(lambda: promotion.promote(registry, bad, "c-review", job_ids=job_ids, today=DAY), "candidate id", "line break")
    refused(
        lambda: promotion.ratify(registry, bad, "c-review", answer("Ratify", CLEAR, "review", "c-review"), job_ids=job_ids),
        "candidate id",
    )
    untouched(registry, original)


@pytest.mark.parametrize("bad", ["c \u00b7 review", "c\nreview"])
def test_a_card_id_the_record_cannot_carry_is_refused_by_name_with_no_banner_item(registry, job_ids, bad):
    registry.write_text(registry.read_text(encoding="utf-8").replace("c-review", json.dumps(bad)[1:-1]), encoding="utf-8")
    original = registry.read_bytes()
    refused(lambda: promotion.promote(registry, CLEAR, bad, job_ids=job_ids, today=DAY), "card id", "line break")
    refused(
        lambda: promotion.ratify(registry, CLEAR, bad, answer("Ratify", CLEAR, "review", "c-review"), job_ids=job_ids),
        "card id",
    )
    untouched(registry, original)


@pytest.mark.parametrize("char", ["\x1c", "\x1d", "\x1e", "\x85", "\u2028"])
def test_an_id_holding_a_splitlines_boundary_is_refused_by_name_with_no_banner_item(registry, job_ids, char):
    bad_candidate = "new" + char + "clear"
    bad_card = "c" + char + "review"
    text = registry.read_text(encoding="utf-8")
    registry.write_text(
        text.replace(CLEAR, json.dumps(bad_candidate)[1:-1]).replace("c-review", json.dumps(bad_card)[1:-1]),
        encoding="utf-8",
    )
    original = registry.read_bytes()
    right = answer("Ratify", CLEAR, "review", "c-review")
    refused(lambda: promotion.promote(registry, bad_candidate, bad_card, job_ids=job_ids, today=DAY), "id", "line break")
    refused(lambda: promotion.ratify(registry, bad_candidate, bad_card, right, job_ids=job_ids), "id", "line break")
    untouched(registry, original)


def test_the_refused_characters_are_exactly_the_delimiter_and_what_splitlines_splits_on():
    refused_set = {chr(c) for c in range(0x10000) if promotion.UNRECORDABLE.search(chr(c))}
    rule = {chr(c) for c in range(0x10000) if len(("a" + chr(c) + "b").splitlines()) > 1} | {"\u00b7"}
    assert refused_set == rule


def test_a_non_gating_promote_is_not_held_up_by_the_record_delimiter(registry, job_ids):
    # The delimiter only matters where a record is emitted; a non-gating flip writes none.
    registry.write_text(registry.read_text(encoding="utf-8").replace("c-build", "c \u00b7 build"), encoding="utf-8")
    result = promotion.promote(registry, CLEAR, "c \u00b7 build", job_ids=job_ids, today=DAY)
    assert result["result"] == "qualified"


# ---- the write -------------------------------------------------------------------------------------


def test_a_non_gating_promote_writes_when_job_ids_is_a_one_shot_generator(registry, job_ids):
    result = promotion.promote(registry, CLEAR, "c-build", job_ids=(j for j in job_ids), today=DAY)
    assert result["result"] == "qualified" and result["written"] is True
    assert record_of(registry, CLEAR)["jobs"]["mechanical_build"]["status"] == "qualified"


def test_a_ratify_writes_when_job_ids_is_a_one_shot_generator(registry, job_ids):
    record = answer("Ratify", CLEAR, "review", "c-review")
    result = promotion.ratify(registry, CLEAR, "c-review", record, job_ids=(j for j in job_ids))
    assert result["result"] == "qualified" and result["written"] is True
    assert record_of(registry, CLEAR)["jobs"]["review"]["status"] == "qualified"


def test_a_result_the_registry_refuses_is_not_written(registry):
    original = registry.read_bytes()
    # `mechanical_build` is not a work kind in this list, so the whole result is refused.
    refused(lambda: promotion.promote(registry, CLEAR, "c-build", job_ids=("review",), today=DAY), "registry would refuse")
    untouched(registry, original)


def test_a_write_keeps_the_file_permission_bits_and_leaves_no_temporary_file(registry, job_ids):
    registry.chmod(0o640)
    promotion.promote(registry, CLEAR, "c-build", job_ids=job_ids, today=DAY)
    assert stat.S_IMODE(registry.stat().st_mode) == 0o640
    assert [p.name for p in registry.parent.iterdir()] == [registry.name]


def test_a_missing_registry_is_refused_by_name(tmp_path, job_ids):
    refused(lambda: promotion.promote(tmp_path / "absent.json", CLEAR, "c-build", job_ids=job_ids, today=DAY), "absent.json")


def test_a_date_that_is_not_a_real_date_is_refused(registry, job_ids):
    original = registry.read_bytes()
    refused(lambda: promotion.promote(registry, CLEAR, "c-build", job_ids=job_ids, today="2026-02-30"), "ISO date")
    untouched(registry, original)


# ---- the command line ------------------------------------------------------------------------------


def test_the_command_line_promotes_a_non_gating_job_and_prints_one_json_object(registry, capsys, scratch_home):
    code = promotion.main(["promote", "--registry", str(registry), "--candidate", CLEAR, "--card", "c-build", "--date", DAY])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["result"] == "qualified"
    assert record_of(registry, CLEAR)["jobs"]["mechanical_build"]["status"] == "qualified"


def test_the_command_line_writes_the_banner_item_for_a_gating_job_and_the_registry_is_untouched(
    registry, tmp_path, capsys, scratch_home
):
    original = registry.read_bytes()
    banner = tmp_path / "banner.json"
    code = promotion.main(
        ["promote", "--registry", str(registry), "--candidate", CLEAR, "--card", "c-review", "--date", DAY,
         "--banner-out", str(banner)]
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["result"] == "banner"
    assert json.loads(banner.read_text(encoding="utf-8")) == out["item"]
    assert registry.read_bytes() == original


def test_the_command_line_ratifies_from_a_record_and_from_a_record_file(registry, tmp_path, capsys, scratch_home):
    record = tmp_path / "answer.txt"
    record.write_text(answer("Ratify", CLEAR, "review", "c-review"), encoding="utf-8")
    code = promotion.main(
        ["ratify", "--registry", str(registry), "--candidate", CLEAR, "--card", "c-review", "--record-file", str(record)]
    )
    assert code == 0 and json.loads(capsys.readouterr().out)["result"] == "qualified"
    assert record_of(registry, CLEAR)["jobs"]["review"]["status"] == "qualified"

    code = promotion.main(
        ["ratify", "--registry", str(registry), "--candidate", OTHER, "--card", "c-old", "--record",
         answer("Hold", OTHER, "review", "c-old")]
    )
    assert code == 0 and json.loads(capsys.readouterr().out)["result"] == "held"


def test_the_command_line_demotes(registry, capsys, scratch_home):
    code = promotion.main(
        ["demote", "--registry", str(registry), "--candidate", QUALIFIED, "--job", "review", "--row", "EO41",
         "--date", DAY, "--reason", "missed a guard BUG"]
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and (out["from"], out["to"], out["card"]) == ("qualified", "report-only", "miss-EO41")


def test_the_command_line_exits_1_on_a_named_refusal_and_writes_nothing(registry, capsys, scratch_home):
    original = registry.read_bytes()
    code = promotion.main(["promote", "--registry", str(registry), "--candidate", FAILED, "--card", "c-failed", "--date", DAY])
    captured = capsys.readouterr()
    assert code == 1 and captured.out == ""
    assert "c-failed" in captured.err and "not clear" in captured.err
    untouched(registry, original)


def test_the_command_line_refuses_a_banner_file_it_cannot_write_by_name_with_no_traceback(
    registry, tmp_path, capsys, scratch_home
):
    original = registry.read_bytes()
    banner = tmp_path / "missing-dir" / "banner.json"
    code = promotion.main(
        ["promote", "--registry", str(registry), "--candidate", CLEAR, "--card", "c-review", "--date", DAY,
         "--banner-out", str(banner)]
    )
    captured = capsys.readouterr()
    assert code == 1 and captured.out == ""
    assert "banner file" in captured.err and str(banner) in captured.err
    assert "Traceback" not in captured.err
    assert not banner.exists()
    untouched(registry, original)


def test_the_command_line_refuses_a_registry_in_a_read_only_directory_by_name_and_leaves_no_temporary_file(
    registry, capsys, scratch_home
):
    original = registry.read_bytes()
    folder = registry.parent
    folder.chmod(0o555)
    try:
        assert not os.access(folder, os.W_OK), "the directory must be read-only for this test to mean anything"
        code = promotion.main(
            ["promote", "--registry", str(registry), "--candidate", CLEAR, "--card", "c-build", "--date", DAY]
        )
        captured = capsys.readouterr()
        assert code == 1 and captured.out == ""
        assert "cannot be written" in captured.err and str(registry) in captured.err
        assert "Traceback" not in captured.err
        untouched(registry, original)
    finally:
        folder.chmod(0o755)
