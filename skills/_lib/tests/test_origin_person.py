"""Configured-person source precedence, token grammar and cached refusals."""

import importlib.util
import json
from pathlib import Path
import os
import subprocess
import sys

import pytest


@pytest.fixture
def reader(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ORIGIN_PERSON", raising=False)
    path = Path(__file__).resolve().parents[1] / "origin_person.py"
    spec = importlib.util.spec_from_file_location("test_origin_person_reader", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.read_origin_person


def configure(tmp_path, value):
    path = tmp_path / ".claude" / "skill-config" / "session-handoff.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"origin_person": value}))


def test_env_over_config(reader, monkeypatch, tmp_path):
    configure(tmp_path, "ConfigPerson")
    monkeypatch.setenv("ORIGIN_PERSON", "EnvPerson2")
    assert reader() == ("EnvPerson2", None)


def test_config_when_env_absent(reader, tmp_path):
    configure(tmp_path, "ConfigPerson2")
    assert reader() == ("ConfigPerson2", None)


def test_unset_refuses(reader):
    person, refusal = reader()
    assert person is None, "unset person fell back to a literal"
    assert "harness config origin_person" in refusal


@pytest.mark.parametrize("value", [None, "", "two words", "Person-Name", "Person_Name", "1Person", "_Person", "Person!", "Person\n", "Pérson", 12, True, []])
def test_config_invalid_refuses(reader, tmp_path, value):
    configure(tmp_path, value)
    person, refusal = reader()
    assert person is None, "malformed config person accepted"
    assert "harness config origin_person" in refusal


@pytest.mark.parametrize("value", ["", "two words", "Person-Name", "Person_Name", "1Person", "_Person", "Person!", "Person\n", "Pérson"])
def test_env_invalid_refuses_without_fallback(reader, monkeypatch, tmp_path, value):
    configure(tmp_path, "ConfigPerson")
    monkeypatch.setenv("ORIGIN_PERSON", value)
    person, refusal = reader()
    assert person is None, "malformed environment person accepted or fell through to config"
    assert "ORIGIN_PERSON" in refusal


@pytest.mark.parametrize("value", ["Person", None])
def test_result_cached_including_refusal(reader, monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("ORIGIN_PERSON", value)
    first = reader()
    monkeypatch.setenv("ORIGIN_PERSON", "ChangedPerson")
    assert reader() == first, "process configuration changed after its first read"


def test_unreadable_override_refuses(reader, tmp_path):
    path = tmp_path / ".claude" / "skill-config" / "session-handoff.json"
    path.parent.mkdir(parents=True)
    path.write_text("{")
    person, refusal = reader()
    assert person is None
    assert "harness config origin_person: cannot read the configured person" in refusal


@pytest.mark.parametrize("value,source", [(None, "harness config origin_person"), ("", "ORIGIN_PERSON"), ("Person-Name", "ORIGIN_PERSON")])
@pytest.mark.parametrize("relative,probe", [
    ("session-handoff/readiness_gate.py", """
reasons = module['check_origin']('verbatim-Andrew "Ship it" (2026-09-02)')
assert reasons and source in reasons[0], 'readiness accepted refused configuration'
"""),
    ("session-handoff/origin_write_rail.py", """
reasons = module['check_values']('R1', {'INTENT': 'MECHANICAL', 'ORIGIN': 'AI-invented', 'GOAL': 'RELIABILITY'})
assert reasons and source in reasons[0], 'value policy accepted refused configuration'
assert source in module['_origin_value_violations']('R1', 'ORIGIN: verbatim-Andrew "Ship it"')[0]
assert module['is_ai_inferred_origin']('ORIGIN: verbatim-Andrew "Ship it"'), 'inference exemption survived refusal'
"""),
    ("orchestrate/pre_seat_lint.py", """
assert not module['origin_has_verbatim_andrew_quote']('verbatim-Andrew "Ship it" (2026-09-02)'), 'lint accepted refused configuration'
reason = module['ratification_stamp_refusal']('**STATUS: RATIFIED 2026-09-02** — Andrew approved', '2026-09-02')
assert reason and source in reason, 'stamp accepted refused configuration'
"""),
    ("_lib/origin_grammar.py", """
try:
    module['parse_origin']('verbatim-Andrew "Ship it" (2026-09-02)')
except module['OriginMalformed'] as error:
    assert source in str(error), str(error)
else:
    raise AssertionError('shared grammar accepted refused configuration')
"""),
    ("_lib/sot_events/importer.py", """
try:
    module['_provenance']('a' * 40, confirmed=True, origin_raw='verbatim-Andrew "Ship it" (2026-09-02)')
except module['ImportRefused'] as error:
    assert source in str(error), str(error)
else:
    raise AssertionError('importer replaced refused configuration with fallback provenance')
"""),
    ("_lib/model_promotion.py", """
try:
    module['ratify']('unused.json', 'candidate', 'card', 'verbatim-Andrew "Ship it" (2026-09-02)', job_ids=())
except module['PromotionError'] as error:
    assert 'must be a structured-election' in str(error), str(error)
else:
    raise AssertionError('a quote cannot ratify a model')
"""),
])
def test_parsers_fail_closed(monkeypatch, tmp_path, relative, probe, value, source):
    monkeypatch.setenv("HOME", str(tmp_path))
    if value is None:
        monkeypatch.delenv("ORIGIN_PERSON", raising=False)
    else:
        monkeypatch.setenv("ORIGIN_PERSON", value)
    script = Path(__file__).resolve().parents[2] / relative
    code = f"import runpy, sys\nsys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\nmodule = runpy.run_path({str(script)!r})\nsource = {source!r}\n" + probe
    result = subprocess.run([sys.executable, "-c", code], env=os.environ.copy(), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
