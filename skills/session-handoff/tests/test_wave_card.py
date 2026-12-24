"""The wave-card templating script — BT4, requested 2026-09-01 at the
#242 close so the card is never re-skinned by hand (`<roadmaps>/wave-current.md` § Queue BT,
row BT4, the (GI) kickoff's input (ac)). The exact sibling of
`pr_count_autodiff.py`'s input shape (per-item JSON in, pure-function core),
pointed at HTML rendering instead of a PASS/FAIL check.

Seams under test:

  parse_header(payload)              --items JSON's "header" object -> WaveHeader
  parse_items(payload)               --items JSON's "items" array -> [WaveCardItem]
  parse_contracts(payload)           --contracts JSON's "contracts" array
                                      -> {item_id: ContractRecord}
  parse_calibration(payload)         --calibration JSON's "calibration"
                                      object -> CalibrationCheckpoint | None
  render_wave_card(header, items,
                    contracts,
                    calibration)     the pure HTML-rendering seam
  _main(argv)                        CLI seam — --items <path> [--contracts
                                      <path>] [--calibration <path>], prints
                                      HTML to stdout, exit 0 (nonzero + a
                                      clean `parser.error` message on
                                      malformed input)

This row's own OUTCOME requires byte-stable output on a fixed input: the
golden-fixture tests below run the CLI against `fixtures/wave_card/
items.json` + `contracts.json` [+ `calibration.json`] (hand-authored,
committed) and assert the printed HTML is byte-identical to
`fixtures/wave_card/expected.html` / `expected_with_calibration.html` (also
committed, literal files — never recomputed by calling `render_wave_card` a
second time and diffing the module against itself, which would prove
nothing about real determinism). A second, independent CLI invocation in
the same test process must produce the identical bytes again, proving
determinism rather than "it happened to match once."

Post-review additions (PR #231, a fresh reviewer + an independent codex
pass): the calibration-section golden fixture (below); the decisions-digest
title-pairing fix, replayed directly (`test_render_decisions_digest_pairs_
with_title_when_no_pr_refs`); the outcomes-section tests (the contract's
`outcome_text` was parsed but never rendered anywhere in the first version);
and the malformed-input CLI tests (a clean `parser.error` exit, never a raw
traceback).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import wave_card as wc

FIXTURES = Path(__file__).parent / "fixtures" / "wave_card"
ITEMS_JSON = FIXTURES / "items.json"
CONTRACTS_JSON = FIXTURES / "contracts.json"
CALIBRATION_JSON = FIXTURES / "calibration.json"
EXPECTED_HTML = FIXTURES / "expected.html"
EXPECTED_WITH_CALIBRATION_HTML = FIXTURES / "expected_with_calibration.html"
SCRIPT = Path(__file__).parent.parent / "wave_card.py"


# ---------------------------------------------------------------------------
# Golden fixture: CLI output byte-identical to the committed expected.html
# ---------------------------------------------------------------------------


def test_golden_fixture_cli_matches_committed_expected_html(capsys):
    exit_code = wc._main(["--items", str(ITEMS_JSON), "--contracts", str(CONTRACTS_JSON)])
    out = capsys.readouterr().out
    assert exit_code == 0
    expected = EXPECTED_HTML.read_text()
    assert out == expected, "wave_card.py's stdout must be byte-identical to the committed golden fixture"


def test_golden_fixture_is_byte_identical_across_two_separate_runs(capsys):
    # The load-bearing determinism proof: run the CLI twice, independently,
    # and diff the two outputs against each other AND against the fixture —
    # not just "the function returns the same string when called with the
    # same object," but "two real invocations of the CLI produce identical
    # bytes," the actual seam a close-time caller crosses.
    exit_code_1 = wc._main(["--items", str(ITEMS_JSON), "--contracts", str(CONTRACTS_JSON)])
    out_1 = capsys.readouterr().out
    exit_code_2 = wc._main(["--items", str(ITEMS_JSON), "--contracts", str(CONTRACTS_JSON)])
    out_2 = capsys.readouterr().out

    assert exit_code_1 == 0 and exit_code_2 == 0
    assert out_1 == out_2, "two runs against the identical input diverged — not byte-stable"
    assert out_1 == EXPECTED_HTML.read_text()


def test_golden_fixture_via_real_subprocess_matches_too():
    # A real `python3 wave_card.py --items ... --contracts ... > card.html`
    # invocation, exactly the documented CLI shape (the contract's own
    # OUTCOME text), not just an in-process call of `_main`.
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--items", str(ITEMS_JSON), "--contracts", str(CONTRACTS_JSON)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.returncode == 0
    assert result.stdout == EXPECTED_HTML.read_text()


def test_contracts_flag_is_optional():
    # "[--contracts <json>]" — the brackets mean optional. Omitting it must
    # not crash, and must still render the items (with blank contract cells).
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--items", str(ITEMS_JSON)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.returncode == 0
    assert "ZZ1" in result.stdout
    assert "<!DOCTYPE html>" in result.stdout


# ---------------------------------------------------------------------------
# Golden fixture: --calibration flag — SKILL.md § 3b(d)'s mandatory,
# always-present calibration-checkpoint section, added post-review (a fresh
# reviewer + codex both flagged its absence as a defect, not a nicety: the
# section is normative on every close, so a script with no way to carry it
# would force a future close back to hand-splicing HTML).
# ---------------------------------------------------------------------------


def test_golden_fixture_with_calibration_matches_committed_expected_html(capsys):
    exit_code = wc._main(
        [
            "--items", str(ITEMS_JSON),
            "--contracts", str(CONTRACTS_JSON),
            "--calibration", str(CALIBRATION_JSON),
        ]
    )
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out == EXPECTED_WITH_CALIBRATION_HTML.read_text()


def test_golden_fixture_with_calibration_is_byte_identical_across_two_runs(capsys):
    argv = [
        "--items", str(ITEMS_JSON),
        "--contracts", str(CONTRACTS_JSON),
        "--calibration", str(CALIBRATION_JSON),
    ]
    exit_code_1 = wc._main(argv)
    out_1 = capsys.readouterr().out
    exit_code_2 = wc._main(argv)
    out_2 = capsys.readouterr().out
    assert exit_code_1 == 0 and exit_code_2 == 0
    assert out_1 == out_2
    assert out_1 == EXPECTED_WITH_CALIBRATION_HTML.read_text()


def test_golden_fixture_with_calibration_via_real_subprocess_matches_too():
    result = subprocess.run(
        [
            sys.executable, str(SCRIPT),
            "--items", str(ITEMS_JSON),
            "--contracts", str(CONTRACTS_JSON),
            "--calibration", str(CALIBRATION_JSON),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.returncode == 0
    assert result.stdout == EXPECTED_WITH_CALIBRATION_HTML.read_text()


def test_calibration_flag_is_optional_and_output_differs_only_by_that_section():
    # Omitting --calibration must be byte-identical to the no-calibration
    # golden fixture; the with-calibration fixture must be a strict
    # prefix-and-suffix match around one inserted <section> — nothing else
    # in the page changes when the flag is added.
    closing_suffix = "  </div>\n</body>\n</html>\n"
    without = EXPECTED_HTML.read_text()
    with_cal = EXPECTED_WITH_CALIBRATION_HTML.read_text()
    assert without.endswith(closing_suffix)
    assert with_cal.endswith(closing_suffix)
    assert with_cal.startswith(without[: -len(closing_suffix)])
    assert "Calibration checkpoint" in with_cal
    assert "Calibration checkpoint" not in without


# ---------------------------------------------------------------------------
# parse_header / parse_items / parse_contracts / parse_calibration —
# the JSON-shape seams
# ---------------------------------------------------------------------------


def test_parse_header_reads_eyebrow_title_lede_stats():
    payload = {
        "header": {
            "eyebrow": "Queue X",
            "title": "T",
            "lede": "L",
            "stats": [{"label": "a", "value": "1", "tone": "good"}],
        }
    }
    header = wc.parse_header(payload)
    assert header.eyebrow == "Queue X"
    assert header.title == "T"
    assert header.lede == "L"
    assert header.stats == (wc.CardStat("a", "1", "good"),)


def test_parse_header_stat_tone_defaults_to_neutral():
    payload = {"header": {"eyebrow": "e", "title": "t", "lede": "l", "stats": [{"label": "a", "value": "1"}]}}
    header = wc.parse_header(payload)
    assert header.stats[0].tone == "neutral"


def test_parse_items_reads_item_id_title_who_outcome_pr_refs():
    payload = {
        "items": [
            {"item_id": "X1", "title": "T1", "who": "sonnet", "outcome": "DONE", "pr_refs": ["repo#1"]},
        ]
    }
    items = wc.parse_items(payload)
    assert len(items) == 1
    assert items[0] == wc.WaveCardItem("X1", "T1", "sonnet", "DONE", ("repo#1",))


def test_parse_items_defaults_outcome_to_done_and_pr_refs_to_empty():
    payload = {"items": [{"item_id": "X1", "title": "T1"}]}
    items = wc.parse_items(payload)
    assert items[0].outcome == "DONE"
    assert items[0].pr_refs == ()
    assert items[0].who == ""


def test_parse_items_preserves_input_order_never_sorts():
    payload = {"items": [{"item_id": "Z9", "title": "z"}, {"item_id": "A1", "title": "a"}]}
    items = wc.parse_items(payload)
    assert [i.item_id for i in items] == ["Z9", "A1"]


def test_parse_contracts_keys_by_item_id():
    payload = {
        "contracts": [
            {
                "item_id": "X1",
                "intent": "CONFIRMED",
                "tag": "BAU",
                "slice": "thin",
                "outcome_text": "o",
                "decisions": ["D1: x"],
            }
        ]
    }
    contracts = wc.parse_contracts(payload)
    assert set(contracts) == {"X1"}
    assert contracts["X1"] == wc.ContractRecord("X1", "CONFIRMED", "BAU", "thin", "o", ("D1: x",))


def test_parse_contracts_empty_payload_is_empty_dict():
    assert wc.parse_contracts({}) == {}
    assert wc.parse_contracts({"contracts": []}) == {}


def test_parse_calibration_reads_state_label_lines_packet_url():
    payload = {
        "calibration": {
            "state_label": "CAL-CHK-9 MINTED 2026-01-01",
            "lines": ["line one", "line two"],
            "packet_url": "https://claude.ai/code/artifact/abc",
        }
    }
    cal = wc.parse_calibration(payload)
    assert cal == wc.CalibrationCheckpoint(
        "CAL-CHK-9 MINTED 2026-01-01", ("line one", "line two"), "https://claude.ai/code/artifact/abc"
    )


def test_parse_calibration_missing_key_is_none():
    assert wc.parse_calibration({}) is None


def test_parse_calibration_empty_object_is_none():
    # An explicit but empty `"calibration": {}` is still "nothing to show" —
    # the flag was technically passed but carries no content, and this
    # module never renders an empty section.
    assert wc.parse_calibration({"calibration": {}}) is None


def test_parse_calibration_no_packet_url_defaults_to_none():
    cal = wc.parse_calibration({"calibration": {"state_label": "quiet", "lines": ["x"]}})
    assert cal.packet_url is None


# ---------------------------------------------------------------------------
# render_wave_card — direct pure-function assertions (independent of the
# golden fixture: hand-reasoned expected substrings, never derived by
# calling render_wave_card a second time and comparing to itself)
# ---------------------------------------------------------------------------


def test_render_escapes_html_special_characters_in_title():
    header = wc.WaveHeader("e", "t", "l", ())
    items = [wc.WaveCardItem("A1", "<script>alert(1)</script> & \"quotes\"", "", "DONE", ())]
    html = wc.render_wave_card(header, items, {})
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert "&amp;" in html


def test_render_is_self_contained_no_external_links():
    header = wc.WaveHeader("e", "t", "l", ())
    html = wc.render_wave_card(header, [], {})
    assert "http://" not in html
    assert "<link" not in html
    assert "fonts.googleapis" not in html


def test_render_includes_prefers_color_scheme_dark_media_query():
    header = wc.WaveHeader("e", "t", "l", ())
    html = wc.render_wave_card(header, [], {})
    assert "prefers-color-scheme: dark" in html


def test_render_outcome_pill_renders_all_five_ledger_outcomes():
    header = wc.WaveHeader("e", "t", "l", ())
    items = [
        wc.WaveCardItem("A", "a", "", outcome, ())
        for outcome in ("DONE", "DEFERRED", "BLOCKED", "ROUTED", "HELD")
    ]
    html = wc.render_wave_card(header, items, {})
    for outcome in ("DONE", "DEFERRED", "BLOCKED", "ROUTED", "HELD"):
        assert outcome in html


def test_render_decisions_digest_only_lists_items_with_decisions():
    header = wc.WaveHeader("e", "t", "l", ())
    items = [wc.WaveCardItem("A1", "has decisions", "", "DONE", ()), wc.WaveCardItem("A2", "no decisions", "", "DONE", ())]
    contracts = {
        "A1": wc.ContractRecord("A1", "CONFIRMED", "BAU", "thin", "o1", ("D1: chose x",)),
        "A2": wc.ContractRecord("A2", "MECHANICAL", "BAU", "thin", "o2", ()),
    }
    html = wc.render_wave_card(header, items, contracts)
    assert "D1: chose x" in html
    # A2 contributed no decision line (empty tuple) — nothing invented for it.
    assert html.count("<div class=\"dec\">") == 1 or html.count('class="dec"') == 1


def test_render_two_calls_with_equal_input_are_byte_identical():
    header = wc.WaveHeader("e", "t", "l", (wc.CardStat("s", "1", "good"),))
    items = [wc.WaveCardItem("A1", "x", "sonnet", "DONE", ("repo#1",))]
    contracts = {"A1": wc.ContractRecord("A1", "CONFIRMED", "BAU", "thin", "o", ("D1: x",))}
    html_1 = wc.render_wave_card(header, items, contracts)
    html_2 = wc.render_wave_card(header, items, contracts)
    assert html_1 == html_2


# ---------------------------------------------------------------------------
# Post-review fix 4 (codex): the decisions digest must pair a PR-less item's
# decision with its TITLE, never repeat the bare item id ("ZZ2 · ZZ2").
# ---------------------------------------------------------------------------


def test_render_decisions_digest_pairs_with_title_when_no_pr_refs():
    header = wc.WaveHeader("e", "t", "l", ())
    items = [wc.WaveCardItem("ZZ2", "the fixture's second row", "", "HELD", ())]
    contracts = {"ZZ2": wc.ContractRecord("ZZ2", "MECHANICAL", "RECORDS", "thin", "o", ("D2: held",))}
    html = wc.render_wave_card(header, items, contracts)
    assert "ZZ2 · ZZ2" not in html
    assert "ZZ2 · the fixture&#x27;s second row" in html


def test_render_decisions_digest_prefers_pr_refs_over_title_when_both_present():
    header = wc.WaveHeader("e", "t", "l", ())
    items = [wc.WaveCardItem("A1", "some title", "", "DONE", ("repo#1", "repo#2"))]
    # outcome_text left blank so only the decisions digest renders an
    # "A1 · <pointer>" line — the outcomes section (a separate seam,
    # covered above) would otherwise also emit "A1 · some title" and
    # muddy this assertion.
    contracts = {"A1": wc.ContractRecord("A1", "CONFIRMED", "BAU", "thin", "", ("D1: x",))}
    html = wc.render_wave_card(header, items, contracts)
    assert "A1 · repo#1, repo#2" in html
    assert "A1 · some title" not in html


# ---------------------------------------------------------------------------
# Post-review fix 3 (codex): the contract's `outcome_text` must actually
# render somewhere ("goals -> items -> outcomes -> decisions" — the
# "outcomes" step of SKILL.md's own layout had no section at all).
# ---------------------------------------------------------------------------


def test_render_outcomes_section_includes_contract_outcome_text():
    header = wc.WaveHeader("e", "t", "l", ())
    items = [wc.WaveCardItem("A1", "some title", "", "DONE", ())]
    contracts = {"A1": wc.ContractRecord("A1", "CONFIRMED", "BAU", "thin", "the outcome sentence ⊢ runnable", ())}
    html = wc.render_wave_card(header, items, contracts)
    assert "the outcome sentence ⊢ runnable" in html
    assert "A1 · some title" in html


def test_render_outcomes_section_skips_items_with_no_outcome_text():
    header = wc.WaveHeader("e", "t", "l", ())
    items = [wc.WaveCardItem("A1", "t1", "", "DONE", ()), wc.WaveCardItem("A2", "t2", "", "DONE", ())]
    contracts = {"A1": wc.ContractRecord("A1", "CONFIRMED", "BAU", "thin", "only A1 has text", ())}
    html = wc.render_wave_card(header, items, contracts)
    assert html.count('class="outc"') == 1


def test_render_outcomes_section_absent_entirely_shows_placeholder():
    header = wc.WaveHeader("e", "t", "l", ())
    html = wc.render_wave_card(header, [], {})
    assert "No outcome text recorded this wave." in html


# ---------------------------------------------------------------------------
# Post-review fix 1 (fresh reviewer + codex, same finding): the mandatory
# calibration-checkpoint section (SKILL.md § 3b(d)) must be renderable
# without hand-splicing HTML.
# ---------------------------------------------------------------------------


def test_render_calibration_section_absent_when_none():
    header = wc.WaveHeader("e", "t", "l", ())
    html = wc.render_wave_card(header, [], {}, calibration=None)
    assert "Calibration checkpoint" not in html


def test_render_calibration_section_included_when_provided():
    header = wc.WaveHeader("e", "t", "l", ())
    cal = wc.CalibrationCheckpoint("quiet", ("mode GROWTH, band met",), None)
    html = wc.render_wave_card(header, [], {}, calibration=cal)
    assert "Calibration checkpoint" in html
    assert "quiet" in html
    assert "mode GROWTH, band met" in html


def test_render_calibration_section_renders_packet_url_as_hyperlink():
    header = wc.WaveHeader("e", "t", "l", ())
    cal = wc.CalibrationCheckpoint("MINTED", (), "https://claude.ai/code/artifact/xyz")
    html = wc.render_wave_card(header, [], {}, calibration=cal)
    assert '<a href="https://claude.ai/code/artifact/xyz">' in html


def test_render_calibration_section_is_last_beneath_decisions_digest():
    header = wc.WaveHeader("e", "t", "l", ())
    items = [wc.WaveCardItem("A1", "t", "", "DONE", ())]
    contracts = {"A1": wc.ContractRecord("A1", "CONFIRMED", "BAU", "thin", "o", ("D1: x",))}
    cal = wc.CalibrationCheckpoint("quiet", ("line",), None)
    html = wc.render_wave_card(header, items, contracts, calibration=cal)
    assert html.index("Decisions") < html.index("Calibration checkpoint")


# ---------------------------------------------------------------------------
# Post-review fix 2 (codex): malformed input reports a clean error and
# exits nonzero, never a raw Python traceback.
# ---------------------------------------------------------------------------


def test_cli_invalid_json_exits_nonzero_with_clean_error(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("not valid json {{{")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--items", str(bad)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "wave_card.py: error:" in result.stderr


def test_cli_missing_item_id_key_exits_nonzero_with_clean_error(tmp_path):
    bad = tmp_path / "items.json"
    bad.write_text('{"items": [{"title": "no id"}]}')
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--items", str(bad)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "item_id" in result.stderr


def test_cli_missing_items_file_exits_nonzero_with_clean_error(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--items", str(tmp_path / "does-not-exist.json")],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "wave_card.py: error:" in result.stderr


def test_cli_non_dict_top_level_json_exits_nonzero_with_clean_error(tmp_path):
    bad = tmp_path / "items.json"
    bad.write_text("[1, 2, 3]")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--items", str(bad)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "wave_card.py: error:" in result.stderr
