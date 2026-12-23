"""Chart spec-value policy, independent of the retired diff/writer surface."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

import origin_write_rail as owr


ELECTION = (
    'structured-election(AskUserQuestion) — elected "Ship" · description "Ship now" · '
    'question "Ship now?" · 2026-09-10 · rejected: "Wait"'
)
QUOTE = 'verbatim-Andrew "Ship it" (2026-09-10)'


def values(origin=QUOTE, intent="CONFIRMED", goal="RELIABILITY"):
    return {"INTENT": intent, "ORIGIN": origin, "GOAL": goal}


@pytest.mark.parametrize("origin", [
    "AI-inferred(from past discussions)", "AI-inferred (from past discussions)",
    "AI-inferred, based on prior tickets", "AI-inferred.",
    QUOTE + " + AI-inferred(from ticket 42)",
    QUOTE + "; AI-inferred(from ticket 42)",
    QUOTE + " + note: AI-inferred(from ticket 42)",
    "reasoned: AI-inferred(from ticket 42)",
    'verbatim-Andrew "Use X + AI-inferred should be forbidden" (ref) + AI-inferred(from ticket 42)',
])
def test_confirmed_inference_refuses(origin):
    violations = owr.check_values("R1", values(origin))
    assert any("R1" in v and "AI-inferred" in v and "CONFIRMED" in v for v in violations)


@pytest.mark.parametrize("origin", [
    QUOTE, ELECTION,
    'sharpen-transcript — Andrew answered "Ship it" to "what ships?" (2026-09-10, recorded)',
    'verbatim-Andrew "We should forbid AI-inferred inside confirmed rows" (chat ref)',
    'verbatim-Andrew "Use X + AI-inferred should be forbidden" (ref)',
    'verbatim-Andrew "Ship it + AI-inferred is not what we mean here" (ref)',
    'verbatim-Andrew "Ship it" (Use X + AI-inferred should be forbidden)',
    ELECTION.replace("Ship now", "Reject A + AI-inferred wording"),
    'verbatim-Andrew "Use a semicolon; AI-inferred is prose here" (ref)',
])
def test_confirming_forms_and_quoted_tokens_pass(origin):
    assert owr.check_values("R1", values(origin)) == []


@pytest.mark.parametrize("intent", ["MECHANICAL", "UNRESOLVED", "BOUNDED_EXPERIMENT"])
def test_nonconfirming_inference_passes(intent):
    assert owr.check_values("R1", values("AI-inferred(from existing behavior)", intent)) == []


@pytest.mark.parametrize("origin", [
    'structured-election(AskUserQuestion) — elected "A" · "desc" · 2026-09-30 · rejected: "B"',
    "structured-election(AskUserQuestion) totally fabricated prose",
    ELECTION.rsplit(" · ", 1)[0],
    ELECTION.replace("2026-09-10", "not-a-date"),
    ELECTION.replace('rejected: "Wait"', "rejected:"),
    ELECTION.replace("2026-09-10", "2026-02-30"),
    "AI-inferred(from the design brief) + " +
    'structured-election(AskUserQuestion) — elected "A" · "desc" · 2026-09-30 · rejected: "B"',
])
def test_malformed_election_in_any_clause_refuses(origin):
    violations = owr.check_values("R1", values(origin, "MECHANICAL"))
    assert any("R1" in v and "structured-election record is malformed" in v for v in violations)


@pytest.mark.parametrize("goal", ["BAU — keep the loop fed", "GROWTHX — not a class", ""])
def test_invalid_goal_refuses(goal):
    assert any("GOAL does not start" in v for v in owr.check_values("R1", values(ELECTION, goal=goal)))


@pytest.mark.parametrize("goal", ["GROWTH", "RELIABILITY", "OBLIGATION", "PERSONAL", "CAPABILITY"])
def test_goal_classes_pass(goal):
    assert owr.check_values("R1", values(ELECTION, goal=goal)) == []


def test_freeform_origin_refuses():
    assert any("none of the valid ORIGIN forms" in v for v in
               owr.check_values("R1", values("person-in-seat(judged)", "MECHANICAL")))


@pytest.mark.parametrize("person,other", [("Andrew", "Morgan2"), ("Morgan2", "Andrew")])
def test_configured_person_origin(monkeypatch, tmp_path, person, other):
    monkeypatch.setenv("ORIGIN_PERSON", person)
    monkeypatch.setenv("HOME", str(tmp_path))
    probe = f"""
import runpy
rail = runpy.run_path({str(Path(owr.__file__))!r})
check = rail['_origin_value_violations']
assert check('R1', 'ORIGIN: verbatim-{other} "Ship it" (2026-09-02)'), 'foreign person accepted'
assert check('R1', 'ORIGIN: verbatim-{person} "Ship it" (2026-09-02)') == [], 'configured person refused'
assert check('R1', 'ORIGIN: verbatim-{person}-suffix "Ship it" (2026-09-02)') == [], 'word boundary narrowed'
"""
    result = subprocess.run([sys.executable, "-c", probe], env=os.environ.copy(), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("suffix", ["Extra", "2", "_Extra"])
def test_configured_person_joined_word_suffix_refused(monkeypatch, tmp_path, suffix):
    monkeypatch.setenv("ORIGIN_PERSON", "Andrew")
    monkeypatch.setenv("HOME", str(tmp_path))
    probe = f"""
import runpy
rail = runpy.run_path({str(Path(owr.__file__))!r})
check = rail['_origin_value_violations']
origin = 'ORIGIN: verbatim-Andrew{suffix} "Ship it" (2026-09-02)'
assert check('R1', origin), 'joined person word accepted'
assert check('R1', origin + ' + AI-invented'), 'joined person word hidden by another form'
assert check('R1', 'ORIGIN: verbatim-Other "Ship it" + AI-invented'), 'foreign person hidden by another form'
"""
    result = subprocess.run([sys.executable, "-c", probe], env=os.environ.copy(), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_diff_cli_is_retired():
    result = subprocess.run([sys.executable, owr.__file__, "--chart-close"], capture_output=True, text=True)
    assert result.returncode != 0 and "diff CLI retired" in result.stderr
