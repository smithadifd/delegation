"""ORIGIN grammar cases, loaded independently of the event importer."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "origin_grammar_under_test", Path(__file__).resolve().parents[1] / "origin_grammar.py"
)
importer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(importer)


def test_parse_origin_reads_verbatim_quote_and_reference() -> None:
    parsed = importer.parse_origin(
        'verbatim-Andrew "do it \u2014 now" (chat, 2026-09-29) plus "ignored"'
    )
    assert parsed == {
        "type": "andrew_quote",
        "quote": "do it \u2014 now",
        "reference": "chat, 2026-09-29",
    }


def test_parse_origin_reads_all_five_election_fields() -> None:
    parsed = importer.parse_origin(
        'structured-election(AskUserQuestion) \u2014 elected "A (Recommended)" '
        '\u00b7 "Adopt it, with \\"care\\"." \u00b7 "Which one?" '
        '\u00b7 2026-09-29T16:35:34Z \u00b7 rejected: "B, kept", C (see notes)'
    )
    assert parsed == {
        "type": "structured_election",
        "instrument": "AskUserQuestion",
        "elected_label": "A (Recommended)",
        "elected_description": 'Adopt it, with "care".',
        "question": "Which one?",
        "date": "2026-09-29",
        "rejected_labels": ["B, kept", "C"],
    }


@pytest.mark.parametrize(
    "origin",
    [
        "AI-inferred(from design)",
        "**Andrew ratified this** without a quotable span",
        'verbatim-Andrew "quote but no reference"',
        "verbatim-Andrew (reference but no quote)",
        "structured-election(AskUserQuestion) \u2014 elected `A` \u00b7 desc "
        "\u00b7 question `Q?` \u00b7 rejected: B",
        "structured-election(AskUserQuestion) \u2014 elected `A` \u00b7 desc "
        "\u00b7 question `Q?` \u00b7 2026-09-29",
    ],
)
def test_parse_origin_refuses_incomplete_instruments(origin: str) -> None:
    with pytest.raises(importer.OriginMalformed):
        importer.parse_origin(origin)


@pytest.mark.parametrize(
    "origin",
    ['verbatim-AndrewX "x" (y)', 'verbatim-Andrew-x "x" (y)'],
)
def test_parse_origin_refuses_verbatim_token_without_word_boundary(
    origin: str,
) -> None:
    with pytest.raises(importer.OriginMalformed):
        importer.parse_origin(origin)


def test_hyphen_suffix_is_malformed_instrument_not_foreign_person():
    with pytest.raises(importer.OriginMalformed) as refusal:
        importer.parse_origin('verbatim-Andrew-suffix "Ship it" (2026-09-02)')
    assert type(refusal.value) is importer.OriginMalformed, "legacy suffix became a foreign person"


def test_parse_origin_refuses_prose_between_token_and_quote() -> None:
    with pytest.raises(importer.OriginMalformed):
        importer.parse_origin(
            'verbatim-Andrew paraphrase; AI wrote "make it so" (see chat)'
        )


@pytest.mark.parametrize("tail", ["AI-invented", "AI-inferred(from a guess)"])
def test_parse_origin_refuses_another_origin_spelling_after_the_reference(
    tail: str,
) -> None:
    with pytest.raises(importer.OriginMalformed):
        importer.parse_origin(f'verbatim-Andrew "x" (a) {tail}')


def _refuses(origin: str) -> None:
    with pytest.raises(importer.OriginMalformed):
        importer.parse_origin(origin)


def test_parse_origin_refuses_comma_then_ai_paraphrase_before_quote() -> None:
    _refuses(
        "verbatim-Andrew, AI paraphrased his position at length and then "
        'invented: "ship it" (ref)'
    )


def test_parse_origin_refuses_dash_then_ai_wrote_before_quote() -> None:
    _refuses('verbatim-Andrew - AI wrote "ship it" (ref)')


def test_parse_origin_refuses_colon_then_session_summary_before_quote() -> None:
    _refuses(
        "verbatim-Andrew: the session summarised the thread; nothing Andrew "
        'said, but a label is "ship it" (2026-09-01)'
    )


def test_parse_origin_refuses_em_dash_then_notes_before_quote() -> None:
    _refuses('verbatim-Andrew \u2014 notes "x" (ref)')


def test_parse_origin_refuses_comma_then_ai_wrote_before_quote() -> None:
    _refuses('verbatim-Andrew, AI wrote "x" (ref)')


def test_parse_origin_refuses_reply_clause_naming_the_ai() -> None:
    _refuses('verbatim-Andrew, attended, in reply to what AI wrote: "x" (ref)')


def test_parse_origin_refuses_reply_clause_carrying_a_quote() -> None:
    _refuses("verbatim-Andrew, in reply to the ask\u201d: \u201cx\u201d (ref)")


def test_parse_origin_keeps_the_dated_attribution_gap() -> None:
    gap = ", 2031-01-05 ~09:3xZ, attended, in reply to the retro's D4 finding: *"
    parsed = importer.parse_origin(f'verbatim-Andrew{gap}"go" (chat)*')
    assert parsed["quote"] == "go" and parsed["reference"] == "chat"


def test_parse_origin_keeps_the_bare_dash_gap() -> None:
    parsed = importer.parse_origin('verbatim-Andrew \u2014 "go" (chat)')
    assert parsed["quote"] == "go"


def test_parse_origin_keeps_historical_separator_before_the_quote() -> None:
    parsed = importer.parse_origin('verbatim-Andrew \u2014 "go" (chat, 2026-09-29)')
    assert parsed["quote"] == "go" and parsed["reference"] == "chat, 2026-09-29"


def test_parse_origin_keeps_bare_id_reply_clause() -> None:
    parsed = importer.parse_origin('verbatim-Andrew, in reply to D4 finding: "go" (chat)')
    assert parsed["quote"] == "go" and parsed["reference"] == "chat"


def test_parse_origin_keeps_the_bare_id_with_note() -> None:
    parsed = importer.parse_origin('verbatim-Andrew, in reply to the D4 note: "go" (chat)')
    assert parsed["quote"] == "go"


def test_parse_origin_keeps_bare_id_with_observation() -> None:
    parsed = importer.parse_origin('verbatim-Andrew, in reply to D4 observation: "go" (chat)')
    assert parsed["quote"] == "go"


def test_parse_origin_keeps_owner_with_ticket_type() -> None:
    parsed = importer.parse_origin("verbatim-Andrew, in reply to the retro's D4 ticket: *\"go\" (chat)*")
    assert parsed["quote"] == "go"


def test_parse_origin_refuses_untested_reply_forms() -> None:
    _refuses('verbatim-Andrew, in reply to approve D4 review: "go" (chat)')
    _refuses('verbatim-Andrew, in reply to go D4 point: "go" (chat)')


def test_parse_origin_refuses_plural_reply_types() -> None:
    for clause in ("D4 notes", "D4 items", "D4 tickets"):
        with pytest.raises(importer.OriginMalformed):
            importer.parse_origin(f'verbatim-Andrew, in reply to {clause}: "go" (chat)')
        assert importer._GAP_REPLY_CLAUSE_RE.match(clause) is None, clause


def test_parse_origin_reads_sharpen_transcript_record() -> None:
    parsed = importer.parse_origin(
        'sharpen-transcript \u2014 elected "Ship it" \u00b7 "Do it now." '
        '\u00b7 "Proceed?" \u00b7 2026-09-29 \u00b7 rejected: Later, Never'
    )
    assert parsed == {
        "type": "sharpen_transcript",
        "quote": "Ship it",
        "elected_description": "Do it now.",
        "question": "Proceed?",
        "date": "2026-09-29",
    }


def test_parse_origin_refuses_incomplete_sharpen_transcript() -> None:
    with pytest.raises(importer.OriginMalformed):
        importer.parse_origin("sharpen-transcript \u2014 elected `A` \u00b7 desc")

@pytest.mark.parametrize(
    "origin",
    [
        'verbatim-Andrew "x" (2026-09-01) AI invented',
        'verbatim-Andrew "x" (2026-09-01) ai-invented',
        'verbatim-Andrew "x" (2026-09-01) AI-Inferred(guess)',
        'verbatim-Andrew "x" (2026-09-01) AI inferred',
        'verbatim-Andrew "x" (2026-09-01) sharpen transcript',
        'verbatim-Andrew "x" AI-invented (2026-09-01)',
        'verbatim-Andrew "x" (AI-inferred, 2026-09-01)',
    ],
)
def test_parse_origin_refuses_disguised_other_origin_spellings(origin: str) -> None:
    _refuses(origin)


@pytest.mark.parametrize(
    "gap",
    [
        ", in reply to nothing Andrew said; the session made up this label: ",
        ", in reply to the model's guess that he would want to ship, the label is: ",
        ", in reply to Claude noting he probably meant *ship it*: ",
        ", in reply to the A.I. said this: ",
        ", in reply to the model, which guessed: ",
        ", in reply to \u00abfoo\u00bb: ",
        ", in reply to Claude: ",
    ],
)
def test_parse_origin_refuses_reply_clause_prose(gap: str) -> None:
    _refuses(f'verbatim-Andrew{gap}"ship it" (ref)')


@pytest.mark.parametrize("goal_class", ["GROWTH", "RELIABILITY", "OBLIGATION", "PERSONAL", "CAPABILITY"])
def test_goal_class_grammar(goal_class: str) -> None:
    match = importer.GOAL_CLASS_RE.match(goal_class + " — outcome")
    assert match is not None, goal_class
    assert match.group(1) == goal_class
    assert importer.GOAL_CLASS_RE.match(goal_class + "X — outcome") is None


def test_calendar_invalid_election_date_is_refused() -> None:
    origin = (
        'structured-election(ask) \u2014 elected "A" \u00b7 description "d" '
        '\u00b7 question "q" \u00b7 2026-02-30 \u00b7 rejected: B'
    )
    with pytest.raises(importer.OriginMalformed, match="calendar date"):
        importer.parse_origin(origin)


@pytest.mark.parametrize("person,other", [("Andrew", "Morgan2"), ("Morgan2", "Andrew")])
@pytest.mark.parametrize("consumer", ["grammar", "importer", "promotion"])
def test_configured_person_across_provenance_consumers(monkeypatch, tmp_path, person, other, consumer):
    import os
    import subprocess
    import sys

    monkeypatch.setenv("ORIGIN_PERSON", person)
    monkeypatch.setenv("HOME", str(tmp_path))
    code = f"""
import sys
sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})
consumer = {consumer!r}
source = 'verbatim-{person} "Ship it" (2026-09-02)'
foreign = 'verbatim-{other} "Ship it" (2026-09-02)'
if consumer == 'promotion':
    import model_promotion
    try:
        model_promotion.ratify('unused.json', 'candidate', 'card', source, job_ids=())
    except model_promotion.PromotionError as error:
        assert 'must be a structured-election' in str(error), str(error)
    else:
        raise AssertionError('a quote cannot ratify a model')
elif consumer == 'importer':
    from sot_events import importer
    parsed = importer._provenance('a' * 40, confirmed=True, origin_raw=source)
    parse_foreign = lambda: importer._provenance('a' * 40, confirmed=True, origin_raw=foreign)
    refusal = importer.ImportRefused
else:
    import origin_grammar
    parsed = origin_grammar.parse_origin(source)
    parse_foreign = lambda: origin_grammar.parse_origin(foreign)
    refusal = origin_grammar.OriginMalformed
if consumer != 'promotion':
    assert parsed['quote'] == 'Ship it', 'configured quote was lost'
    assert parsed['reference'] == '2026-09-02', 'configured reference was replaced'
    try:
        parse_foreign()
    except refusal:
        pass
    else:
        raise AssertionError('foreign person accepted')
"""
    result = subprocess.run([sys.executable, "-c", code], env=os.environ.copy(), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_origin_malformed_is_one_class_however_the_parser_is_loaded() -> None:
    import sys

    path = Path(__file__).resolve().parents[1] / "election_record.py"

    def load(name: str):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    first = load("election_record_loaded_as_a")
    second = load("election_record_loaded_as_b")
    assert first.OriginMalformed is second.OriginMalformed
    assert importer.OriginMalformed is first.OriginMalformed
