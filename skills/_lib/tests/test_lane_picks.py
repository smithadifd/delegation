"""The lane-picks defect rule and the picks log reader.

Records are written by hand here so each guarded condition is flipped on its
own: the other-pool check, the quota-left check, the qualified-model check, the
burn-versus-protect check, the unavailable reading and the malformed-log
refusal. ``scripts/tests/test_lane_pick.py`` covers the writer.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lane_picks  # noqa: E402

READING_OK = {
    "status": "ok",
    "detail": None,
    "windows": [{"label": "7d", "status": "healthy", "remaining_percent": 80.0, "detail": None}],
}
READING_EMPTY = {
    "status": "ok",
    "detail": None,
    "windows": [{"label": "7d", "status": "tight", "remaining_percent": 0.0, "detail": None}],
}
READING_UNAVAILABLE = {
    "status": "UNAVAILABLE",
    "detail": "window is absent from the omp usage sample",
    "windows": [{"label": "7d", "status": "UNAVAILABLE", "remaining_percent": None,
                 "detail": "window is absent from the omp usage sample"}],
}


def burn_item(pool="openai-codex", qualified=("openai-codex/gpt-5.6-sol",), direction="burn"):
    return {
        "item_id": f"guidance-{pool}-{direction}",
        "pool": pool,
        "direction": direction,
        "reason": "reset friday",
        "starts": "2026-10-19",
        "expires": "2026-10-25",
        "qualified_models": None if qualified is None else list(qualified),
    }


def record(pick_pool="xai-grok", items=None, readings=None, guidance_status="ok", **fields):
    base = {
        "schema": lane_picks.SCHEMA,
        "at": "2026-10-19T12:00:00Z",
        "id": "AA1",
        "kind": "build",
        "round": "1",
        "work_kind": "mechanical_build",
        "launch": "20261019T120000Z-1-1",
        "line": "LANE_PICK=model xai-oauth/grok-4.6 (resolved from work kind); job build",
        "model": "xai-oauth/grok-4.6",
        "source": "work-kind",
        "pool": pick_pool,
        "readings": {"openai-codex": copy.deepcopy(READING_OK),
                     "xai-grok": copy.deepcopy(READING_OK)} if readings is None else readings,
        "guidance": {"status": guidance_status, "detail": None,
                     "items": [burn_item()] if items is None else items},
    }
    base.update(fields)
    return base


def test_a_burn_on_another_pool_with_quota_and_a_qualified_model_is_a_defect():
    found = lane_picks.find_defects([record()])
    assert len(found) == 1, "a pick on another pool while a burned pool had quota and a qualified model must be flagged"
    line = found[0].describe()
    assert line.startswith("DEFECT: pick AA1 build r1 at 2026-10-19T12:00:00Z used xai-oauth/grok-4.6 (xai-grok)")
    assert "guidance guidance-openai-codex-burn" in line
    assert "openai-codex/gpt-5.6-sol" in line


def test_a_pick_on_the_burned_pool_is_not_a_defect():
    assert lane_picks.find_defects([record(pick_pool="openai-codex")]) == [], (
        "a pick on the burned pool itself follows the guidance"
    )


def test_a_burned_pool_with_no_quota_left_is_not_a_defect():
    readings = {"openai-codex": copy.deepcopy(READING_EMPTY)}
    assert lane_picks.find_defects([record(readings=readings)]) == [], (
        "guidance on a pool with no quota left never makes a pick a defect"
    )


def test_one_exhausted_window_means_no_quota_even_when_another_has_some():
    reading = copy.deepcopy(READING_OK)
    reading["windows"].append({"label": "5h", "status": "tight", "remaining_percent": 0.0, "detail": None})
    assert lane_picks.quota_left(reading) is False
    assert lane_picks.find_defects([record(readings={"openai-codex": reading})]) == []


def test_an_unavailable_reading_is_not_a_defect():
    readings = {"openai-codex": copy.deepcopy(READING_UNAVAILABLE)}
    assert lane_picks.quota_left(readings["openai-codex"]) is None
    assert lane_picks.find_defects([record(readings=readings)]) == [], (
        "an unreadable quota reading cannot show quota left, so it supports no defect"
    )


def test_a_missing_reading_for_the_burned_pool_is_not_a_defect():
    assert lane_picks.find_defects([record(readings={})]) == []


@pytest.mark.parametrize("qualified", [(), None])
def test_a_burned_pool_with_no_qualified_model_is_not_a_defect(qualified):
    items = [burn_item(qualified=qualified)]
    assert lane_picks.find_defects([record(items=items)]) == [], (
        "guidance never makes an unqualified model eligible"
    )


def test_a_protect_item_is_never_a_defect():
    items = [burn_item(direction="protect")]
    assert lane_picks.find_defects([record(items=items)]) == [], (
        "a protect note on another pool is not a burn"
    )


def test_unavailable_guidance_is_not_a_defect():
    assert lane_picks.find_defects([record(guidance_status="UNAVAILABLE")]) == []


def test_a_pick_with_no_known_pool_counts_as_another_pool():
    assert len(lane_picks.find_defects([record(pick_pool=None)])) == 1


def test_each_burn_item_that_breaks_the_rule_is_its_own_defect():
    items = [burn_item(), burn_item(pool="google-antigravity-gemini",
                                    qualified=("google-antigravity/gemini-3.8-flash",))]
    readings = {"openai-codex": copy.deepcopy(READING_OK),
                "google-antigravity-gemini": copy.deepcopy(READING_OK)}
    found = lane_picks.find_defects([record(items=items, readings=readings)])
    assert [d.item["pool"] for d in found] == ["openai-codex", "google-antigravity-gemini"]


def write_log(tmp_path, *lines):
    log = tmp_path / lane_picks.PICKS_FILENAME
    log.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return log


def test_check_scratch_reads_the_log_in_the_scratch(tmp_path):
    write_log(tmp_path, json.dumps(record()), json.dumps(record(pick_pool="openai-codex")))
    defects, count, present = lane_picks.check_scratch(tmp_path)
    assert (len(defects), count, present) == (1, 2, True)


def test_check_scratch_without_a_log_says_so_and_finds_nothing(tmp_path):
    assert lane_picks.check_scratch(tmp_path) == ([], 0, False)


def test_a_line_that_is_not_json_fails_closed_naming_file_and_line(tmp_path):
    log = write_log(tmp_path, json.dumps(record()), "{not json")
    with pytest.raises(lane_picks.PickLogError) as raised:
        lane_picks.check_scratch(tmp_path)
    assert f"{log}:2" in str(raised.value), "a malformed log must be refused by name, not read as clean"


@pytest.mark.parametrize("drop", ["guidance", "readings", "model", "pool", "source", "schema", "line",
                                  "launch", "at", "kind", "id", "round", "work_kind"])
def test_a_record_missing_a_field_fails_closed_naming_the_field(tmp_path, drop):
    broken = record()
    del broken[drop]
    write_log(tmp_path, json.dumps(broken))
    with pytest.raises(lane_picks.PickLogError) as raised:
        lane_picks.check_scratch(tmp_path)
    assert drop in str(raised.value)


def test_a_reading_with_a_read_window_but_no_number_fails_closed(tmp_path):
    broken = record()
    broken["readings"]["openai-codex"]["windows"][0]["remaining_percent"] = "plenty"
    write_log(tmp_path, json.dumps(broken))
    with pytest.raises(lane_picks.PickLogError) as raised:
        lane_picks.check_scratch(tmp_path)
    assert "remaining_percent" in str(raised.value)


def test_an_unknown_guidance_direction_fails_closed(tmp_path):
    broken = record(items=[burn_item(direction="spend")])
    write_log(tmp_path, json.dumps(broken))
    with pytest.raises(lane_picks.PickLogError) as raised:
        lane_picks.check_scratch(tmp_path)
    assert "direction" in str(raised.value)


def test_a_log_that_is_not_a_file_fails_closed(tmp_path):
    (tmp_path / lane_picks.PICKS_FILENAME).mkdir()
    with pytest.raises(lane_picks.PickLogError):
        lane_picks.check_scratch(tmp_path)


def test_blank_lines_are_ignored(tmp_path):
    write_log(tmp_path, "", json.dumps(record()), "   ")
    assert lane_picks.check_scratch(tmp_path)[1] == 1


# --- record validation: every documented field, its type and its invariants ---


def broken_record(mutate):
    rec = record()
    mutate(rec)
    return rec


def refused(tmp_path, rec):
    write_log(tmp_path, json.dumps(rec))
    with pytest.raises(lane_picks.PickLogError) as raised:
        lane_picks.check_scratch(tmp_path)
    return str(raised.value)


def test_a_complete_record_is_accepted(tmp_path):
    write_log(tmp_path, json.dumps(record()))
    assert lane_picks.check_scratch(tmp_path)[1] == 1


def test_an_unavailable_window_with_a_text_percent_and_no_detail_is_refused(tmp_path):
    def mutate(rec):
        rec["readings"]["openai-codex"]["windows"][0] = {
            "label": "7d", "status": "UNAVAILABLE", "remaining_percent": "plenty", "detail": None}

    message = refused(tmp_path, broken_record(mutate))
    assert "remaining_percent" in message, "a text percent on an unavailable window must be refused by name"


def test_an_unavailable_window_with_no_detail_is_refused(tmp_path):
    def mutate(rec):
        rec["readings"]["openai-codex"]["windows"] = [
            {"label": "7d", "status": "UNAVAILABLE", "remaining_percent": None, "detail": None},
            {"label": "5h", "status": "healthy", "remaining_percent": 50.0, "detail": None}]

    assert "needs a 'detail'" in refused(tmp_path, broken_record(mutate))


def test_an_unavailable_window_that_carries_a_number_is_refused(tmp_path):
    def mutate(rec):
        rec["readings"]["openai-codex"]["windows"].append(
            {"label": "5h", "status": "UNAVAILABLE", "remaining_percent": 40.0, "detail": "why"})

    assert "must not carry 'remaining_percent'" in refused(tmp_path, broken_record(mutate))


def test_an_unknown_window_status_is_refused(tmp_path):
    def mutate(rec):
        rec["readings"]["openai-codex"]["windows"][0]["status"] = "plentiful"

    assert "'status' must be one of" in refused(tmp_path, broken_record(mutate))


@pytest.mark.parametrize("percent", [None, 100.5, -1])
def test_a_read_window_needs_a_number_from_zero_to_a_hundred(tmp_path, percent):
    def mutate(rec):
        rec["readings"]["openai-codex"]["windows"][0]["remaining_percent"] = percent

    assert "remaining_percent" in refused(tmp_path, broken_record(mutate))


def test_a_window_without_its_detail_key_is_refused(tmp_path):
    def mutate(rec):
        del rec["readings"]["openai-codex"]["windows"][0]["detail"]

    assert "missing field 'detail'" in refused(tmp_path, broken_record(mutate))


def test_an_ok_reading_with_no_readable_window_is_refused(tmp_path):
    def mutate(rec):
        rec["readings"]["openai-codex"] = copy.deepcopy(READING_UNAVAILABLE)
        rec["readings"]["openai-codex"]["status"] = "ok"

    assert "needs at least one readable window" in refused(tmp_path, broken_record(mutate))


def test_an_unavailable_reading_that_holds_a_readable_window_is_refused(tmp_path):
    def mutate(rec):
        rec["readings"]["openai-codex"]["status"] = "UNAVAILABLE"
        rec["readings"]["openai-codex"]["detail"] = "why"

    assert "must not hold a readable window" in refused(tmp_path, broken_record(mutate))


def test_an_unavailable_reading_needs_a_detail(tmp_path):
    def mutate(rec):
        rec["readings"]["openai-codex"] = copy.deepcopy(READING_UNAVAILABLE)
        rec["readings"]["openai-codex"]["detail"] = None

    assert "needs a 'detail'" in refused(tmp_path, broken_record(mutate))


def test_unavailable_guidance_needs_a_detail_and_lists_nothing(tmp_path):
    no_detail = broken_record(lambda rec: rec["guidance"].update(status="UNAVAILABLE", items=[]))
    assert "needs a 'detail'" in refused(tmp_path, no_detail)
    with_items = broken_record(lambda rec: rec["guidance"].update(status="UNAVAILABLE", detail="why"))
    assert "must not list items" in refused(tmp_path, with_items)


@pytest.mark.parametrize("field,value,needle", [
    ("starts", "2026-13-40", "ISO date"),
    ("expires", "tomorrow", "ISO date"),
    ("reason", "  ", "must not be blank"),
    ("qualified_models", [3], "model ids"),
])
def test_a_guidance_item_with_a_bad_field_is_refused(tmp_path, field, value, needle):
    rec = record()
    rec["guidance"]["items"][0][field] = value
    assert needle in refused(tmp_path, rec)


def test_only_a_burn_item_carries_qualified_models(tmp_path):
    rec = record(items=[burn_item(direction="protect", qualified=("openai-codex/gpt-5.6-sol",))])
    assert "only a burn item" in refused(tmp_path, rec)


@pytest.mark.parametrize("key,value", [
    ("at", "yesterday"),
    ("kind", "deploy"),
    ("line", "no prefix"),
    ("id", " "),
    ("launch", 7),
])
def test_a_top_level_field_with_a_bad_value_is_refused(tmp_path, key, value):
    assert key in refused(tmp_path, record(**{key: value}))


def test_the_picked_pool_and_each_burned_pool_need_a_reading(tmp_path):
    only_burn = record(readings={"openai-codex": copy.deepcopy(READING_OK)})
    assert "no reading recorded for pool 'xai-grok'" in refused(tmp_path, only_burn)
    only_pick = record(readings={"xai-grok": copy.deepcopy(READING_OK)})
    assert "no reading recorded for pool 'openai-codex'" in refused(tmp_path, only_pick)


def test_a_malformed_record_never_suppresses_a_defect(tmp_path):
    good = record()
    bad = record(id="BB2")
    bad["readings"]["openai-codex"]["windows"][0]["remaining_percent"] = "plenty"
    write_log(tmp_path, json.dumps(good), json.dumps(bad))
    with pytest.raises(lane_picks.PickLogError):
        lane_picks.check_scratch(tmp_path)


# --- the launch notes: every live launch needs a pick record ---


def write_launches(tmp_path, *lines):
    path = tmp_path / lane_picks.LAUNCHES_FILENAME
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return path


def launch_line(token="20261019T120000Z-1-1", row="AA1", kind="build", round_="1",
                model="xai-oauth/grok-4.6"):
    return "\t".join([token, row, kind, round_, model])


def test_a_launch_with_its_record_is_accounted_for(tmp_path):
    write_log(tmp_path, json.dumps(record()))
    write_launches(tmp_path, launch_line())
    defects, count, present = lane_picks.check_scratch(tmp_path)
    assert (len(defects), count, present) == (1, 1, True)


def test_a_launch_with_no_record_fails_closed_naming_the_launch(tmp_path):
    write_log(tmp_path, json.dumps(record()))
    write_launches(tmp_path, launch_line(), launch_line(token="20261019T120100Z-2-2", row="BB2", kind="review"))
    with pytest.raises(lane_picks.PickLogError) as raised:
        lane_picks.check_scratch(tmp_path)
    message = str(raised.value)
    assert "live launch BB2 review r1 (xai-oauth/grok-4.6) has no pick record" in message
    assert "launch 20261019T120100Z-2-2" in message
    assert "AA1" not in message, "only the launch without a record is named"


def test_launches_with_no_picks_log_at_all_fail_closed(tmp_path):
    write_launches(tmp_path, launch_line())
    with pytest.raises(lane_picks.PickLogError) as raised:
        lane_picks.check_scratch(tmp_path)
    assert "has no pick record" in str(raised.value)


def test_a_record_with_no_launch_token_does_not_account_for_a_launch(tmp_path):
    write_log(tmp_path, json.dumps(record(launch=None)))
    write_launches(tmp_path, launch_line())
    with pytest.raises(lane_picks.PickLogError):
        lane_picks.check_scratch(tmp_path)


@pytest.mark.parametrize("line", ["only\tthree\tfields", "a\tb\tc\td\t", "a\tb\tc\td\te\tf"])
def test_a_malformed_launch_line_fails_closed(tmp_path, line):
    path = write_launches(tmp_path, line)
    with pytest.raises(lane_picks.PickLogError) as raised:
        lane_picks.check_scratch(tmp_path)
    assert f"{path}:1" in str(raised.value)


def test_a_launch_note_that_is_not_a_file_fails_closed(tmp_path):
    (tmp_path / lane_picks.LAUNCHES_FILENAME).mkdir()
    with pytest.raises(lane_picks.PickLogError):
        lane_picks.check_scratch(tmp_path)


def test_a_scratch_with_neither_file_has_nothing_to_check(tmp_path):
    assert lane_picks.check_scratch(tmp_path) == ([], 0, False)
