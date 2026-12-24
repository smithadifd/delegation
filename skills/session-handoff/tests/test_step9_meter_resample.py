"""STEP 9 meter resample — the close-time rail that a stamp's meter line
was sampled at write time, not carried from earlier in the sitting (CC5;
session #280 retro finding 9).

Seams under test:

  normalize_meter_value            the compare-canonicalization seam
  check_step9_meter_resample(...)  accounting seam (pass/violate)
  _main(argv)                      CLI seam, wired like pr_head_sha_check

The two fixtures this row's own OUTCOME requires:

  (a) stamp meters equal the STEP 9 resample → passes
  (b) the #280 shape, replayed: Grok Build stamped 0% while STEP 9
      sampled 23% → STOPs the write, naming both values

Plus: a stamp key STEP 9 did not sample FAILs (for a required key); extra
STEP 9 keys are fine; empty stamp meters pass only when the sample still
carries all three required keys; omitting one required key from the live
sample FAILs even when the stamp does not claim it; `0` and `0%` match
each other.

DE8 r1 added `anthropic_usage` as a fourth required key; DE8 r2 reverses
that (see the module docstring) — `anthropic_usage` stays in `METER_KEYS`
and every "complete sample" fixture below still carries all four keys, but
it is no longer in `REQUIRED_LIVE_METER_KEYS`, and a missing, blank, or
mismatched `anthropic_usage` sample is advisory (`MeterCheckResult.advisory`),
never a FAIL.

This module never shells out to `omp usage` / `anthropic_usage.py` / a
meter command and no test here makes a live call.
"""

from __future__ import annotations

import json
import pytest

import step9_meter_resample as smr


def _complete(**overrides):
    """A complete four-key sample, with `overrides` applied on top."""
    base = {"omp_usage": "12%", "grok_build": "23%", "codex_7d": "40%", "anthropic_usage": "40%"}
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# (a) stamp matches STEP 9 sample → passes
# ---------------------------------------------------------------------------


def test_a_matching_meters_pass():
    stamp = _complete()
    step9 = _complete()
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is True
    assert result.message is None


def test_percent_and_bare_number_normalize_equal():
    stamp = _complete()
    step9 = _complete(grok_build=23)
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is True


def test_named_meter_keys_are_the_four_step9_names():
    assert smr.METER_KEYS == ("omp_usage", "grok_build", "codex_7d", "anthropic_usage")


def test_required_live_meter_keys_excludes_anthropic_usage():
    """DE8 r2: anthropic_usage stays a named meter but is no longer required
    for the write to proceed."""
    assert smr.REQUIRED_LIVE_METER_KEYS == ("omp_usage", "grok_build", "codex_7d")
    assert smr.ADVISORY_METER_KEYS == ("anthropic_usage",)


# ---------------------------------------------------------------------------
# (b) the #280 shape: Grok stamped 0% vs 23% at write → STOPs
# ---------------------------------------------------------------------------


def test_b_session_280_grok_carried_zero_fails():
    """Grok Build meter stamped 0% while STEP 9 sampled 23%."""
    stamp = _complete(grok_build="0%")
    step9 = _complete(grok_build="23%")
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is False
    assert "grok_build" in result.message
    assert "0%" in result.message
    assert "23%" in result.message


def test_b_omp_usage_carried_earlier_value_fails():
    stamp = _complete(omp_usage="5%")
    step9 = _complete(omp_usage="18%")
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is False
    assert "omp_usage" in result.message


def test_b_codex_7d_carried_earlier_value_fails():
    stamp = _complete(codex_7d="10%")
    step9 = _complete(codex_7d="55%")
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is False
    assert "codex_7d" in result.message


def test_anthropic_usage_mismatch_is_advisory_not_blocking():
    """DE8 r2's own new-behaviour fixture: the live Claude plan meter
    stamped from an earlier read while the final resample shows a
    different value is reported, but never stops the write — the exact
    #280 shape (b) above, but for the one key the write must not gate on."""
    stamp = _complete(anthropic_usage="18%")
    step9 = _complete(anthropic_usage="40%")
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is True
    assert result.message is None
    assert result.advisory is not None
    assert "anthropic_usage" in result.advisory
    assert "18%" in result.advisory
    assert "40%" in result.advisory


# ---------------------------------------------------------------------------
# Adjacent regression fixtures
# ---------------------------------------------------------------------------


def test_stamp_claims_meter_step9_did_not_sample_fails():
    stamp = {"grok_build": "0%"}
    step9 = {"omp_usage": "12%"}
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is False
    assert "did not resample" in result.message
    assert "grok_build" in result.message


def test_extra_step9_keys_not_in_stamp_are_fine():
    stamp = {"omp_usage": "12%"}
    step9 = _complete()
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is True


def test_empty_stamp_meters_pass_when_sample_is_complete():
    result = smr.check_step9_meter_resample({}, _complete())
    assert result.passed is True
    assert result.message is None


def test_step9_sample_omitting_required_meter_fails():
    """A stamp/step9 pair that omits one of the three mandatory fresh
    meters from the live sample STOPs the write, even when the stamp
    does not claim the omitted key (the prior PASS hole)."""
    stamp = {"omp_usage": "12%", "grok_build": "23%"}
    step9 = {"omp_usage": "12%", "grok_build": "23%", "anthropic_usage": "40%"}
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is False
    assert "omitted required key" in result.message
    assert "codex_7d" in result.message


def test_step9_sample_omitting_anthropic_usage_does_not_fail():
    """DE8 r2's own new-behaviour fixture: anthropic_usage omitted entirely
    from the live sample never fails the write, even though the stamp
    claims a value for it — it is reported in `.advisory` instead."""
    stamp = _complete()
    step9 = {"omp_usage": "12%", "grok_build": "23%", "codex_7d": "40%"}
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is True
    assert result.message is None
    assert result.advisory is not None
    assert "anthropic_usage" in result.advisory
    assert "did not resample" in result.advisory


@pytest.mark.parametrize("sampled", [None, "", "   "])
def test_blank_required_step9_samples_fail_as_missing(sampled):
    result = smr.check_step9_meter_resample(
        _complete(),
        _complete(grok_build=sampled),
    )
    assert result.passed is False
    assert "omitted required key(s) or has blank value(s)" in result.message
    assert "grok_build" in result.message


@pytest.mark.parametrize("sampled", [None, "", "   "])
def test_blank_anthropic_usage_sample_does_not_fail(sampled):
    """DE8 r2: a blank anthropic_usage sample is advisory, not a FAIL — the
    stamp's own claim ("40%" from `_complete()`) no longer matches, so it
    is reported, but the write proceeds."""
    result = smr.check_step9_meter_resample(
        _complete(),
        _complete(anthropic_usage=sampled),
    )
    assert result.passed is True
    assert result.message is None
    assert result.advisory is not None
    assert "anthropic_usage" in result.advisory


def test_anthropic_usage_unavailable_is_a_legitimate_matching_reading():
    """`UNAVAILABLE` is anthropic_usage.py's own documented failure value —
    a legitimate recorded reading, not a missing one. A stamp and a live
    sample that both carry it match cleanly, no advisory raised."""
    stamp = _complete(anthropic_usage="UNAVAILABLE")
    step9 = _complete(anthropic_usage="UNAVAILABLE")
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is True
    assert result.message is None
    assert result.advisory is None


def test_anthropic_usage_unavailable_final_sample_is_advisory_not_blocking():
    """A stamped percentage against a final sample that came back
    UNAVAILABLE is a real mismatch — reported, never blocking."""
    stamp = _complete(anthropic_usage="40%")
    step9 = _complete(anthropic_usage="UNAVAILABLE")
    result = smr.check_step9_meter_resample(stamp, step9)
    assert result.passed is True
    assert result.message is None
    assert result.advisory is not None
    assert "anthropic_usage" in result.advisory
    assert "40%" in result.advisory
    assert "UNAVAILABLE" in result.advisory


def test_zero_and_zero_percent_match():
    assert smr.normalize_meter_value(0) == smr.normalize_meter_value("0%")
    result = smr.check_step9_meter_resample(
        _complete(grok_build=0),
        _complete(grok_build="0%"),
    )
    assert result.passed is True


def test_normalize_strips_whitespace_and_case():
    assert smr.normalize_meter_value(" 23 % ") == "23"
    assert smr.normalize_meter_value("23%") == "23"


# ---------------------------------------------------------------------------
# CLI seam — file arg and stdin, exit codes match PASS/FAIL
# ---------------------------------------------------------------------------


def _payload_matching():
    return {"stamp": _complete(), "step9": _complete()}


def _payload_mismatching():
    return {"stamp": _complete(grok_build="0%"), "step9": _complete(grok_build="23%")}


def test_cli_stdin_pass(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(_payload_matching())))
    rc = smr._main(["-"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "PASS"


def test_cli_stdin_fail_names_both_values(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(_payload_mismatching())))
    rc = smr._main(["-"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAIL" in out
    assert "0%" in out
    assert "23%" in out


def test_cli_file_arg_pass(tmp_path, capsys):
    p = tmp_path / "meters.json"
    p.write_text(json.dumps(_payload_matching()))
    rc = smr._main([str(p)])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "PASS"


def test_cli_empty_input_fails_missing_required_samples(monkeypatch, capsys):
    """DE8 r2: empty input still FAILs on the three required keys, but
    names only those three — no stamp claim exists to raise an
    anthropic_usage advisory, so it is absent from the output entirely."""
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(""))
    rc = smr._main(["-"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAIL" in out
    assert "omitted required key" in out
    assert "omp_usage" in out
    assert "grok_build" in out
    assert "codex_7d" in out
    assert "anthropic_usage" not in out
