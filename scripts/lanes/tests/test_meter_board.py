"""Behavioral coverage for the combined pool snapshot and runway rule.

All meter inputs are frozen fixtures. Notification assertions use an injected
fake; no test invokes a live meter, notifier, subprocess, or network endpoint.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

import anthropic_usage as au
import meter_board as mb
from usage_engine_setup import _configured_usage_engine, isolated_environment, real_engine


RUNWAY_FIXTURE = Path(__file__).parent / "fixtures" / "meter_board_runway.json"
OMP_USAGE_FIXTURE = (
    Path(__file__).parent / "fixtures" / "omp_usage_sample_2026-09-28.txt"
)


def _config():
    """The loaded configuration: the example baseline under the declared engine."""
    return mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH)


def _windows():
    """The declared windows of the loaded configuration."""
    return mb.declared_windows(_config())


def _runway_fixtures():
    return json.loads(RUNWAY_FIXTURE.read_text(encoding="utf-8"))


def _frozen_reading(name):
    data = _runway_fixtures()[name]
    return au.UsageReading(**data)


def _posture(name):
    reading = _frozen_reading(name)
    assessments = mb.assess_declared_pools(
        reading,
        _runway_fixtures()["omp_usage_text"], windows=_windows()
    )
    return mb.render_posture_assessment(assessments)


def test_posture_is_lean_when_binding_quota_share_is_below_window_share():
    assert _posture("reference_tight") == (
        "Posture (meter board): LEAN — Claude 7d binding window has "
        "24.0% quota share remaining < 47.0% window share remaining."
    ), "a below-window-share primary pool must resolve LEAN, never NORMAL"


def test_posture_is_normal_at_the_runway_boundary():
    assert _posture("boundary") == (
        "Posture (meter board): NORMAL — Claude 5h binding window has "
        "50.0% quota share remaining >= 50.0% window share remaining."
    )


def test_posture_fails_closed_when_primary_meter_data_is_malformed():
    data = _runway_fixtures()["healthy"]
    data["raw"]["seven_day"]["utilization"] = "not-a-number"
    reading = au.UsageReading(**data)
    assessments = mb.assess_declared_pools(
        reading,
        _runway_fixtures()["omp_usage_text"], windows=_windows()
    )

    assert mb.render_posture_assessment(assessments) == (
        "Posture (meter board): UNAVAILABLE — primary Claude pool 7d "
        "unavailable: utilization is missing or invalid."
    ), "malformed primary meter data must fail closed to UNAVAILABLE, never NORMAL"


def test_posture_is_unavailable_when_primary_pool_is_unavailable():
    assert _posture("unavailable").startswith(
        "Posture (meter board): UNAVAILABLE — primary Claude pool "
    )


class FakeNotifier:
    def __init__(self, error=None):
        self.messages = []
        self.error = error

    def __call__(self, message):
        self.messages.append(message)
        if self.error is not None:
            raise self.error


def _ok_reading(raw=None):
    return au.UsageReading(
        status="ok",
        checked_at="2026-09-20T23:15:00Z",
        raw=raw
        or {
            "five_hour": {"utilization": 40.0, "resets_at": "2026-09-21T02:50:00+00:00"},
            "seven_day": {"utilization": 13.0, "resets_at": "2026-09-25T00:00:00+00:00"},
            "limits": [],
        },
    )


def _unavailable_reading(refusal=au.REFUSAL_NETWORK, detail="network error: timed out", age="unknown"):
    return au.UsageReading(
        status=au.UNAVAILABLE,
        checked_at="2026-09-20T23:15:00Z",
        refusal=refusal,
        detail=detail,
        last_reading_age=age,
    )


# ---------------------------------------------------------------------------
# Anthropic half
# ---------------------------------------------------------------------------


def test_render_anthropic_section_ok_reading_uses_format_board():
    section = mb.render_anthropic_section(_ok_reading())
    assert "Claude plan meter (checked 2026-09-20T23:15:00Z):" in section
    assert "5h: 40.0%" in section


def test_render_anthropic_section_unavailable_reading_names_refusal_and_age():
    section = mb.render_anthropic_section(
        _unavailable_reading(refusal=au.REFUSAL_UNAUTHORIZED, detail="401 from the usage endpoint", age="2026-09-19T10:00:00Z")
    )
    assert au.UNAVAILABLE in section
    assert "2026-09-19T10:00:00Z" in section
    assert au.REFUSAL_UNAUTHORIZED in section
    assert "401 from the usage endpoint" in section


# ---------------------------------------------------------------------------
# omp usage half — structured pools
# ---------------------------------------------------------------------------


def test_render_omp_section_structured_pools_renders_one_line_each():
    pools = [
        {"label": "xai-oauth", "percent": 35, "resets_at": "2026-09-21T00:00:00Z"},
        {"label": "google-antigravity", "percent": 82, "resets_at": "2026-09-22T00:00:00Z"},
    ]
    section = mb.render_omp_section(omp_pools=pools)
    assert "secondary usage pools:" in section
    assert "xai-oauth: 35% (resets 2026-09-21T00:00:00Z)" in section
    assert "google-antigravity: 82% (resets 2026-09-22T00:00:00Z)" in section


def test_render_omp_section_structured_pool_missing_percent_is_unavailable():
    pools = [{"label": "codex", "resets_at": "unknown"}]
    section = mb.render_omp_section(omp_pools=pools)
    assert f"codex: {au.UNAVAILABLE}% (resets unknown)" in section


# ---------------------------------------------------------------------------
# omp usage half — verbatim paste, and its as-of marker (DE8 r2)
# ---------------------------------------------------------------------------


def test_render_omp_section_verbatim_paste_is_indented_under_its_header():
    section = mb.render_omp_section(omp_usage_text="xai-oauth: 35%\ngoogle-antigravity: 82%")
    assert "secondary usage pools (pasted verbatim," in section
    assert "  xai-oauth: 35%" in section
    assert "  google-antigravity: 82%" in section


def test_render_omp_section_verbatim_paste_with_as_of_names_it():
    section = mb.render_omp_section(omp_usage_text="xai-oauth: 35%", omp_usage_as_of="fetched 10s ago")
    assert "as of fetched 10s ago" in section
    assert "as-of unknown" not in section


def test_render_omp_section_verbatim_paste_without_as_of_states_unknown():
    """DE8 r2's own new-behaviour fixture: a caller that supplies a paste
    with no as-of marker gets an explicit `as-of unknown`, never a silent
    omission that would let a stale paste render identically to a fresh
    one."""
    section = mb.render_omp_section(omp_usage_text="xai-oauth: 35%")
    assert "as-of unknown" in section


def test_render_omp_section_blank_as_of_string_also_states_unknown():
    section = mb.render_omp_section(omp_usage_text="xai-oauth: 35%", omp_usage_as_of="   ")
    assert "as-of unknown" in section


# ---------------------------------------------------------------------------
# omp usage half — empty/missing paste
# ---------------------------------------------------------------------------


def test_render_omp_section_no_pools_and_no_text_states_not_sampled():
    section = mb.render_omp_section()
    assert section == "secondary usage pools: not sampled for this print"


def test_render_omp_section_blank_text_states_not_sampled():
    section = mb.render_omp_section(omp_usage_text="   \n  \n")
    assert section == "secondary usage pools: not sampled for this print"


def test_render_omp_section_empty_pools_list_falls_through_to_text():
    """An empty `omp_pools` list is falsy — the same "nothing supplied"
    path as `None`, not a zero-pool board of its own."""
    section = mb.render_omp_section(omp_pools=[], omp_usage_text="xai-oauth: 35%", omp_usage_as_of="now")
    assert "pasted verbatim" in section


# ---------------------------------------------------------------------------
# Combined board — both halves, including an UNAVAILABLE Anthropic half
# ---------------------------------------------------------------------------


def test_render_meter_board_joins_both_sections_ok_and_structured():
    board = mb.render_meter_board(
        _ok_reading(),
        omp_pools=[{"label": "xai-oauth", "percent": 35, "resets_at": "r"}],
    )
    assert "Claude plan meter" in board
    assert "xai-oauth: 35%" in board


def _assurance_board():
    return mb.render_meter_board(
        _ok_reading(),
        config=mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH),
        assurance_work_kind="review",
        assurance_builder="claude-opus-5-5",
    )


def test_render_meter_board_assurance_uses_the_toolkit_model_selection_script():
    assert mb.MODEL_SELECTION_PATH == Path(mb.__file__).resolve().parents[2] / "scripts" / "model-selection.sh"
    assert mb.MODEL_SELECTION_PATH.is_file()
    assert _assurance_board().splitlines()[-1] == "full-assurance"


def test_render_meter_board_assurance_runs_the_supplied_model_selection_script(tmp_path, monkeypatch):
    rejecting = tmp_path / "reject.sh"
    rejecting.write_text(
        # core reads exit 1 as "cannot run"; any other nonzero exit is a broken guard
        "model_selection_check() { return 1; }\n"
        "model_selector_drivable() { return 1; }\n"
        "model_identity_family() { case \"$1\" in claude-*) printf '%s\\n' anthropic ;; *) printf '%s\\n' other ;; esac; }\n"
        "model_retired_pool_policy() { printf '%s\\n' "
        "'{\"version\":1,\"rules\":[{\"kind\":\"retired\",\"patterns\":[\"none-retired\"],"
        "\"refusal\":\"pool_config_retired_pool\"}]}'; }\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mb, "MODEL_SELECTION_PATH", rejecting)

    assert _assurance_board().splitlines()[-1].startswith("reduced-assurance: no review model outside")


def test_render_meter_board_unavailable_anthropic_half_still_renders_omp_half():
    board = mb.render_meter_board(
        _unavailable_reading(),
        omp_usage_text="xai-oauth: 35%",
        omp_usage_as_of="fetched 10s ago",
    )
    assert au.UNAVAILABLE in board
    assert "xai-oauth: 35%" in board
    assert "as of fetched 10s ago" in board


def test_render_meter_board_unavailable_anthropic_half_and_unsampled_omp_half():
    """Both sides degraded at once still print a stated line each, never a
    silent gap — the module docstring's own "never omitted" contract."""
    board = mb.render_meter_board(_unavailable_reading())
    assert au.UNAVAILABLE in board
    assert "secondary usage pools: not sampled for this print" in board


# ---------------------------------------------------------------------------
# Tight-runway receipt — frozen meters plus an injected notifier
# ---------------------------------------------------------------------------

def test_real_omp_sample_routes_antigravity_bullets_to_both_sub_pools():
    assessments = mb.assess_declared_pools(
        _frozen_reading("healthy"),
        OMP_USAGE_FIXTURE.read_text(encoding="utf-8"), windows=_windows()
    )
    by_window = {(item.pool_id, item.label): item for item in assessments}
    gemini = by_window[("google-antigravity-gemini", "7d")]
    shared = by_window[("google-antigravity-shared", "7d")]

    assert (
        shared.status != au.UNAVAILABLE
        and shared.remaining_quota_share == Decimal("1")
    ), "google-antigravity-shared must be available with its own 0.0% weekly usage"
    assert (
        gemini.status != au.UNAVAILABLE
        and gemini.remaining_quota_share == Decimal("0.783")
    ), "google-antigravity-gemini must retain its own 21.7% weekly usage"


def test_high_shared_bullet_does_not_tighten_gemini_pool():
    sample = OMP_USAGE_FIXTURE.read_text(encoding="utf-8")
    sample = "\n".join(
        line.replace("0.0% used", "95.0% used")
        if "Claude & GPT (shared) (Weekly)" in line
        else line
        for line in sample.splitlines()
    )
    assessments = mb.assess_declared_pools(_frozen_reading("healthy"), sample, windows=_windows())
    by_window = {(item.pool_id, item.label): item for item in assessments}

    assert by_window[("google-antigravity-shared", "7d")].status == "tight", (
        "a high shared weekly bullet must tighten google-antigravity-shared"
    )
    assert by_window[("google-antigravity-gemini", "7d")].status == "healthy", (
        "a high shared weekly bullet must leave google-antigravity-gemini untouched"
    )


def test_real_omp_sample_preserves_other_provider_values():
    assessments = mb.assess_declared_pools(
        _frozen_reading("healthy"),
        OMP_USAGE_FIXTURE.read_text(encoding="utf-8"), windows=_windows()
    )
    remaining = {
        (item.pool_id, item.label): item.remaining_quota_share
        for item in assessments
    }

    assert remaining[("openai-codex", "7d")] == Decimal("0.98")
    assert remaining[("xai-grok", "7d")] == Decimal("0.14")


def test_retired_opencode_block_in_a_dated_sample_prints_no_line_and_leaks_nowhere():
    sample = OMP_USAGE_FIXTURE.read_text(encoding="utf-8")
    assert "Opencode Go" in sample, "the dated capture must still carry the retired block"

    assessments = mb.assess_declared_pools(_frozen_reading("healthy"), sample, windows=_windows())
    assert not [item for item in assessments if "opencode" in item.pool_id], (
        "a retired OpenCode Go block must not become an assessed window"
    )
    remaining = {
        (item.pool_id, item.label): item.remaining_quota_share for item in assessments
    }
    assert remaining[("openai-codex", "7d")] == Decimal("0.98"), (
        "the retired block's 0.0% weekly line must not be read as the Codex window above it"
    )

    receipt = mb.build_snapshot_receipt(
        _frozen_reading("healthy"), omp_usage_text=sample, omp_usage_as_of="fixture", pool_config=_config()
    )
    # The raw sample is embedded verbatim and indented; every board line the
    # board itself writes starts at column 0.
    board_lines = [line for line in receipt.text.splitlines() if not line.startswith(" ")]
    assert not [line for line in board_lines if "opencode" in line.lower()], (
        "the board must print no OpenCode line for a retired pool"
    )
    assert "opencode" not in (receipt.warning or "").lower()


def test_fable_weekly_uses_seven_day_duration_through_public_assessment():
    reading = au.UsageReading(
        status="ok",
        checked_at="2026-09-21T00:00:00Z",
        raw={
            "five_hour": {
                "utilization": 10.0,
                "resets_at": "2026-09-21T02:30:00Z",
            },
            "seven_day": {
                "utilization": 40.0,
                "resets_at": "2026-09-24T07:00:00Z",
            },
            "limits": [
                {
                    "is_active": True,
                    "scope": {"model": {"display_name": "Fable"}},
                    "percent": 5.0,
                    "resets_at": "2026-09-27T23:00:00Z",
                }
            ],
        },
    )
    assessment = next(
        item
        for item in mb.assess_declared_pools(reading, "", windows=_windows())
        if item.pool_id == "claude" and item.label == "fable-weekly"
    )

    assert assessment.status == "tight", (
        "fable-weekly must be tight when 95% quota remains with 167/168 of its "
        "seven-day window remaining"
    )
    assert assessment.remaining_window_share == Decimal(167) / Decimal(168), (
        "fable-weekly remaining ratio must use the declared seven-day duration"
    )


def test_binding_windows_cover_five_hour_and_weekly_limits():
    notifier = FakeNotifier()
    receipt = mb.build_snapshot_receipt(
        _frozen_reading("healthy"),
        omp_usage_text=_runway_fixtures()["binding_windows_omp_usage"],
        omp_usage_as_of="fixture",
        notifier=notifier, pool_config=_config()
    )

    assert receipt.warning == (
        "TIGHT-RUNWAY HEADS-UP: Grok 7d 20.0% quota remaining < "
        "85.7% window remaining; Google Antigravity Gemini 5h 20.0% quota "
        "remaining < 80.0% window remaining. Notification only; work continues."
    ), (
        "tightest binding-window selection must choose the 5h and weekly "
        "binders and emit one notification-only heads-up"
    )
    assert notifier.messages == [receipt.warning], (
        "all tight binding windows must share exactly one notification"
    )
    for binding in ("Grok 7d", "Google Antigravity Gemini 5h"):
        assert receipt.text.count(binding) == 1, (
            f"binding-window fact must appear once, not once per model: {binding}"
        )


def test_every_declared_window_is_assessed():
    assessments = mb.assess_declared_pools(
        _frozen_reading("healthy"),
        _runway_fixtures()["binding_windows_omp_usage"], windows=_windows()
    )
    assessed = {(item.pool_id, item.label) for item in assessments}
    declared = {(item.pool_id, item.label) for item in _windows()}

    assert assessed == declared, "every declared window must be assessed"


def test_missing_window_is_unavailable_not_healthy():
    omp_text = _runway_fixtures()["binding_windows_omp_usage"]
    omp_text = "\n".join(line for line in omp_text.splitlines() if "Gemini (5 Hour)" not in line)
    assessments = mb.assess_declared_pools(_frozen_reading("healthy"), omp_text, windows=_windows())
    gemini_5h = next(
        item
        for item in assessments
        if item.pool_id == "google-antigravity-gemini" and item.label == "5h"
    )
    assert gemini_5h.status == au.UNAVAILABLE, (
        "unavailable window must remain unavailable rather than being treated as healthy"
    )
    receipt = mb.build_snapshot_receipt(
        _frozen_reading("healthy"),
        omp_usage_text=omp_text,
        omp_usage_as_of="fixture", pool_config=_config()
    )
    assert "Runway: Google Antigravity Gemini 5h UNAVAILABLE" in receipt.text, (
        "unavailable window must render explicitly and remain non-blocking"
    )
    assert "Google Antigravity Gemini 5h" not in (receipt.warning or ""), (
        "unavailable window must never create a tight-runway notification"
    )


def test_unparseable_window_is_explicitly_unavailable():
    omp_text = _runway_fixtures()["binding_windows_omp_usage"].replace(
        "resets in 4h",
        "reset unavailable",
    )
    assessments = mb.assess_declared_pools(_frozen_reading("healthy"), omp_text, windows=_windows())
    gemini_5h = next(
        item
        for item in assessments
        if item.pool_id == "google-antigravity-gemini" and item.label == "5h"
    )
    receipt = mb.build_snapshot_receipt(_frozen_reading("healthy"), omp_usage_text=omp_text, pool_config=_config())

    assert gemini_5h.status == au.UNAVAILABLE
    assert "Runway: Google Antigravity Gemini 5h UNAVAILABLE" in receipt.text
    assert "non-blocking" in receipt.text


def test_unknown_declared_window_duration_is_unavailable():
    spec = mb.PoolWindowSpec("fixture", "Fixture", "billing-cycle", None)
    assessment = mb._assess_values(spec, 50, Decimal(10), "in 10s")

    assert assessment.status == au.UNAVAILABLE
    assert "duration cannot be established" in assessment.detail



def test_reference_76_percent_used_with_79_of_168_hours_left_warns():
    notifier = FakeNotifier()
    receipt = mb.build_snapshot_receipt(
        _frozen_reading("reference_tight"),
        omp_usage_text=_runway_fixtures()["omp_usage_text"],
        omp_usage_as_of="fixture",
        notifier=notifier, pool_config=_config()
    )

    assert receipt.warning is not None, (
        "reference inequality must warn: 24% quota remaining is below "
        "79/168 (47.0%) window remaining"
    )
    assert "Claude 7d 24.0% quota remaining < 47.0% window remaining" in receipt.warning, (
        "reference inequality must classify only the 7d pool as tight"
    )
    assert notifier.messages == [receipt.warning], (
        "tight runway must send exactly one injected notification"
    )
    assert "?" not in receipt.warning, "tight-runway heads-up must never be a question"
    assert receipt.text.count("secondary usage pools") == 1, (
        "a seat receipt must contain exactly one pool snapshot"
    )


def test_healthy_case_is_explicit_and_does_not_notify():
    notifier = FakeNotifier()
    receipt = mb.build_snapshot_receipt(
        _frozen_reading("healthy"),
        omp_usage_text=_runway_fixtures()["omp_usage_text"],
        omp_usage_as_of="fixture",
        notifier=notifier, pool_config=_config()
    )

    assert receipt.warning is None, (
        "healthy runway must not warn when 60% quota remains over 47.0% of the window"
    )
    assert notifier.messages == [], "healthy runway must not notify"
    assert "Runway: Claude 7d healthy" in receipt.text, (
        "healthy runway must be stated explicitly"
    )
    assert "non-blocking" in receipt.text, "healthy runway must remain non-blocking"


def test_equal_remaining_shares_are_healthy_boundary():
    notifier = FakeNotifier()
    receipt = mb.build_snapshot_receipt(
        _frozen_reading("boundary"),
        omp_usage_text=_runway_fixtures()["omp_usage_text"],
        omp_usage_as_of="fixture",
        notifier=notifier, pool_config=_config()
    )

    assert receipt.warning is None, (
        "boundary must not warn because the confirmed rule is strict less-than"
    )
    assert notifier.messages == [], "equal remaining shares must not notify"
    assert receipt.text.count("50.0% quota remaining >= 50.0% window remaining") == 1, (
        "equal windows must be healthy while only the tightest binding window is stated"
    )


def test_unavailable_reading_is_explicit_nonblocking_and_does_not_notify(
    capsys, monkeypatch, tmp_path
):
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    reading = _frozen_reading("unavailable")
    notifier = FakeNotifier()
    omp_text = _runway_fixtures()["omp_usage_text"]

    rc = mb._main(
        [],
        anthropic_reader=lambda **_kwargs: reading,
        omp_usage_reader=lambda: mb.OmpUsageSample(omp_text, "fixture"),
        notifier=notifier,
    )
    output = capsys.readouterr().out

    assert rc == 0, "UNAVAILABLE meter must remain non-blocking at the command boundary"
    assert "Runway: Claude 5h, 7d, fable-weekly UNAVAILABLE" in output, (
        "every unavailable Claude window must be stated explicitly"
    )
    assert "non-blocking" in output, "UNAVAILABLE runway path must say it is non-blocking"
    assert notifier.messages == [], "UNAVAILABLE meter must never be guessed into a warning"
    assert output.count("Posture (meter board):") == 1, (
        "command receipt must carry the posture line even when the meter is UNAVAILABLE"
    )


def test_notifier_failure_cannot_block_the_snapshot():
    notifier = FakeNotifier(error=ValueError("fixture failure"))
    try:
        receipt = mb.build_snapshot_receipt(
            _frozen_reading("reference_tight"),
            omp_usage_text=_runway_fixtures()["omp_usage_text"],
            omp_usage_as_of="fixture",
            notifier=notifier, pool_config=_config()
        )
    except Exception as exc:
        pytest.fail(f"notifier failure must remain non-blocking: {exc}")

    assert receipt.notification_error == "notifier raised", (
        "non-blocking notifier failure must remain explicit in the receipt"
    )
    assert "notification: UNAVAILABLE" in receipt.text, (
        "failed notification delivery must be stated without suppressing the snapshot"
    )


@pytest.mark.parametrize("argv,timeout", [
    ([], 10),
    (["--timeout", "0"], 0),
    (["--timeout", "37"], 37),
], ids=["default-timeout", "zero-timeout", "explicit-timeout"])
def test_command_samples_omp_once_and_prints_one_receipt(
    capsys, monkeypatch, tmp_path, argv, timeout
):
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    calls = []
    anthropic_calls = []
    notifier = FakeNotifier()

    def fake_omp_usage():
        calls.append("omp usage")
        return mb.OmpUsageSample(_runway_fixtures()["omp_usage_text"], "fixture")

    def fake_anthropic_reader(**kwargs):
        anthropic_calls.append(kwargs)
        return _frozen_reading("reference_tight")

    rc = mb._main(
        argv,
        anthropic_reader=fake_anthropic_reader,
        omp_usage_reader=fake_omp_usage,
        notifier=notifier,
    )
    output = capsys.readouterr().out

    assert rc == 0, "tight runway notification must not block command startup"
    assert [call["timeout"] for call in anthropic_calls] == [timeout], (
        "command must forward the default or explicit timeout unchanged"
    )
    assert calls == ["omp usage"], "command must snapshot omp usage exactly once"
    assert output.count("Claude plan meter") == 1, (
        "command must print the Claude snapshot exactly once"
    )
    assert output.count("secondary usage pools") == 1, (
        "command must print the omp usage snapshot exactly once"
    )
    assert notifier.messages == [
        "TIGHT-RUNWAY HEADS-UP: Claude 7d 24.0% quota remaining < "
        "47.0% window remaining. Notification only; work continues."
    ], "command must deliver one non-question heads-up through the injected notifier"
    assert output.count("Posture (meter board):") == 1, (
        "command receipt must carry the posture line"
    )


def test_receipt_carries_posture_line_when_omp_is_not_sampled():
    receipt = mb.build_snapshot_receipt(
        _frozen_reading("healthy"),
        omp_usage_text=None,
        notifier=FakeNotifier(), pool_config=_config()
    )
    assert receipt.text.count("Posture (meter board):") == 1, (
        "receipt must carry the posture line even when omp usage is not sampled"
    )


# ---------------------------------------------------------------------------
# No SPEND verdict; hand-entered ledger reporting
# ---------------------------------------------------------------------------

SNAPSHOT = datetime(2026, 9, 21, 0, 0, tzinfo=timezone.utc)
SNAPSHOT_TEXT = "2026-09-21T00:00:00Z"


def _spend_down_reading():
    return au.UsageReading(
        status="ok",
        checked_at=SNAPSHOT_TEXT,
        raw={
            "five_hour": {"utilization": 50.0, "resets_at": "2026-09-21T02:30:00Z"},
            "seven_day": {"utilization": 50.0, "resets_at": "2026-09-24T12:00:00Z"},
            "limits": [],
        },
    )


def _grok_underused():
    return (
        "Xai OAuth — 1 account\n"
        "  ● Weekly limit  20% used · resets in 1d\n"
    )


def _tight_gemini():
    return (
        "Google Antigravity — 1 account\n"
        "  ● a@example.com\n"
        "      ● Gemini (5 Hour)  90% used · resets in 1h\n"
    )


def _manual_path(tmp_path, document):
    path = tmp_path / "pool-manual.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_receipt_never_emits_a_spend_line_even_with_a_spend_down_pool():
    receipt = mb.build_snapshot_receipt(
        _spend_down_reading(),
        omp_usage_text=_grok_underused() + _tight_gemini(),
        omp_usage_as_of="fixture",
        pool_config=mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH),
        as_of=SNAPSHOT,
    )
    assert not any(line.startswith("SPEND:") for line in receipt.text.splitlines()), (
        "the board must not emit a SPEND line even for an underused spend-down pool"
    )
    assert "TIGHT-RUNWAY HEADS-UP: Google Antigravity Gemini" in receipt.text
    assert "Runway: Grok 7d healthy" in receipt.text


def test_fresh_manual_model_pool_is_reported(tmp_path):
    path = _manual_path(
        tmp_path,
        {
            "model_pools": [
                {
                    "pool": "xai-grok",
                    "model": "grok-4.6",
                    "window": "7d",
                    "remaining_percent": 80,
                    "resets_at": "2026-09-22T06:00:00Z",
                    "as_of": "2026-09-20",
                }
            ]
        },
    )
    receipt = mb.build_snapshot_receipt(
        _spend_down_reading(),
        omp_usage_text="",
        omp_usage_as_of="fixture",
        pool_config=mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH),
        manual_path=path,
        as_of=SNAPSHOT,
    )
    assert (
        "Manual ledger: xai-grok grok-4.6 80% remaining of 7d "
        "(as of 2026-09-20)."
    ) in receipt.text
    assert not any(line.startswith("SPEND:") for line in receipt.text.splitlines())


def test_stale_manual_entry_is_labelled(tmp_path):
    path = _manual_path(
        tmp_path,
        {
            "model_pools": [
                {
                    "pool": "xai-grok",
                    "model": "grok-4.6",
                    "window": "7d",
                    "remaining_percent": 80,
                    "resets_at": "2026-09-22T06:00:00Z",
                    "as_of": "2026-09-13",
                }
            ]
        },
    )
    receipt = mb.build_snapshot_receipt(
        _spend_down_reading(),
        omp_usage_text="",
        omp_usage_as_of="fixture",
        manual_path=path,
        as_of=SNAPSHOT, pool_config=_config()
    )
    assert "STALE" in receipt.text
    assert "ignored for verdicts" in receipt.text


def test_banked_reset_is_reported(tmp_path):
    path = _manual_path(
        tmp_path, {"banked_reset": [{"pool": "xai-grok", "as_of": "2026-09-20"}]}
    )
    receipt = mb.build_snapshot_receipt(
        _spend_down_reading(),
        omp_usage_text="",
        omp_usage_as_of="fixture",
        manual_path=path,
        as_of=SNAPSHOT, pool_config=_config()
    )
    assert "Manual ledger: xai-grok banked_reset: available (as of 2026-09-20)." in receipt.text
    stale = mb.build_snapshot_receipt(
        _spend_down_reading(),
        omp_usage_text="",
        omp_usage_as_of="fixture",
        manual_path=_manual_path(
            tmp_path, {"banked_reset": [{"pool": "xai-grok", "as_of": "2026-09-01"}]}
        ),
        as_of=SNAPSHOT, pool_config=_config()
    )
    assert "banked_reset: available (as of 2026-09-01) STALE" in stale.text


def test_missing_and_malformed_manual_files_do_not_block(tmp_path):
    missing = mb.build_snapshot_receipt(
        _spend_down_reading(),
        omp_usage_text=_grok_underused(),
        omp_usage_as_of="fixture",
        pool_config=mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH),
        manual_path=tmp_path / "absent.json",
        as_of=SNAPSHOT,
    )
    assert "Manual ledger" not in missing.text
    broken = tmp_path / "pool-manual.json"
    broken.write_text("{not json", encoding="utf-8")
    receipt = mb.build_snapshot_receipt(
        _spend_down_reading(),
        omp_usage_text=_grok_underused(),
        omp_usage_as_of="fixture",
        pool_config=mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH),
        manual_path=broken,
        as_of=SNAPSHOT,
    )
    assert "Manual ledger: UNAVAILABLE" in receipt.text
    assert not any(line.startswith("SPEND:") for line in receipt.text.splitlines())


def test_manual_dollar_balance_appears_in_receipt(tmp_path):
    path = _manual_path(
        tmp_path,
        {
            "model_pools": [
                {
                    "pool": "xai-grok",
                    "model": "grok-4.6",
                    "window": "7d",
                    "remaining_usd": 8,
                    "limit_usd": 10,
                    "resets_at": "2026-09-22T06:00:00Z",
                    "as_of": "2026-09-20",
                }
            ]
        },
    )
    receipt = mb.build_snapshot_receipt(
        _spend_down_reading(),
        omp_usage_text="",
        omp_usage_as_of="fixture",
        manual_path=path,
        as_of=SNAPSHOT, pool_config=_config()
    )
    assert "$8 remaining of $10 7d" in receipt.text


def test_future_manual_entry_is_ignored(tmp_path):
    path = _manual_path(
        tmp_path,
        {
            "model_pools": [
                {
                    "pool": "xai-grok",
                    "model": "grok-4.6",
                    "window": "7d",
                    "remaining_percent": 80,
                    "resets_at": "2026-09-22T06:00:00Z",
                    "as_of": "2026-09-22",
                }
            ]
        },
    )
    receipt = mb.build_snapshot_receipt(
        _spend_down_reading(),
        omp_usage_text="",
        omp_usage_as_of="fixture",
        manual_path=path,
        as_of=SNAPSHOT, pool_config=_config()
    )
    assert "as_of is in the future" in receipt.text


def test_command_refuses_without_a_configured_root(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    rc = mb._main(
        [],
        anthropic_reader=lambda **_kwargs: _spend_down_reading(),
        omp_usage_reader=lambda: mb.OmpUsageSample(_grok_underused(), "fixture"),
        now=lambda: SNAPSHOT,
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err == (
        "meter_board: pool config was not loaded because no root is configured: "
        "no harness root is set — export HARNESS_ROOT=/absolute/path/to/root, "
        "or set harness_root.root to that path in the skill's config.json\n"
    )
    assert captured.out == ""


def test_meter_board_does_not_import_harness_paths():
    tree = ast.parse(Path(mb.__file__).read_text(encoding="utf-8"))
    imports = [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ]
    imports.extend(
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    )
    assert not any(name.split(".")[0] == "harness_paths" for name in imports), (
        "meter_board must not import the loop-layer harness_paths module"
    )


@pytest.fixture
def root_inputs(tmp_path, monkeypatch):
    home = tmp_path / "home"
    toolkit = tmp_path / "toolkit"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    monkeypatch.delenv("LEDGER_DB", raising=False)
    monkeypatch.setattr(mb, "ROOT", toolkit)
    monkeypatch.chdir(tmp_path)
    override = home / ".claude/skill-config/session-handoff.json"
    override.parent.mkdir(parents=True)
    return toolkit, override


def _root_artifacts(root, day="20"):
    root.mkdir(parents=True, exist_ok=True)
    config = root / "pool-config.json"
    config.write_bytes((POOL_CONFIG_FIXTURES / "codex-only.json").read_bytes())
    manual = _manual_path(root, {"banked_reset": [{"pool": "xai-grok", "as_of": f"2026-09-{day}"}]})
    return config, manual


def _root_command(args=()):
    return mb._main(
        list(args),
        anthropic_reader=lambda **_kwargs: _spend_down_reading(),
        omp_usage_reader=lambda: mb.OmpUsageSample("", "fixture"),
        now=lambda: SNAPSHOT,
    )


def _assert_root_artifacts(output):
    assert "Manual ledger: xai-grok banked_reset: available (as of 2026-09-20)." in output
    runway = [line for line in output.splitlines() if line.startswith("Runway:")]
    assert any("Codex" in line for line in runway), "selected pool config must supply the Codex window"
    assert not any("Grok" in line for line in runway), "selected pool config must disable the Grok window"


@pytest.mark.parametrize("packaged", ["missing", "conflicting"])
def test_command_uses_external_root_ignoring_packaged_config(
    tmp_path, root_inputs, capsys, packaged
):
    toolkit, override = root_inputs
    root = tmp_path / "root"
    _root_artifacts(root)
    override.write_text(json.dumps({"harness_root": {"root": str(root)}}))
    if packaged == "conflicting":
        decoy = tmp_path / "decoy"
        _root_artifacts(decoy, "19")
        config = toolkit / "skills/session-handoff/config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"harness_root": {"root": str(decoy)}}))
    assert _root_command() == 0
    captured = capsys.readouterr()
    _assert_root_artifacts(captured.out)
    assert "as of 2026-09-19" not in captured.out
    assert captured.err == ""


def test_packaged_root_alone_does_not_configure_board(tmp_path, root_inputs, monkeypatch, capsys):
    toolkit, _ = root_inputs
    root = tmp_path / "packaged-root"
    _root_artifacts(root)
    config = toolkit / "skills/session-handoff/config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"harness_root": {"root": str(root)}}))
    monkeypatch.setattr(mb, "build_snapshot_receipt", lambda *a, **k: pytest.fail("meter receipt must not run without a root"))
    assert _root_command() == 2, "packaged root must be ignored"
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "meter_board: pool config was not loaded because no root is configured: "
        "no harness root is set — export HARNESS_ROOT=/absolute/path/to/root, "
        "or set harness_root.root to that path in the skill's config.json\n"
    )


def test_environment_root_precedes_user_override(tmp_path, root_inputs, monkeypatch, capsys):
    _, override = root_inputs
    root, decoy = tmp_path / "env-root", tmp_path / "user-root"
    _root_artifacts(root)
    _root_artifacts(decoy, "19")
    override.write_text(json.dumps({"harness_root": {"root": str(decoy)}}))
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    assert _root_command() == 0
    output = capsys.readouterr().out
    _assert_root_artifacts(output)
    assert "as of 2026-09-19" not in output


@pytest.mark.parametrize("body", ["{invalid", "[]", "unreadable"])
def test_invalid_external_override_refuses_before_meter(root_inputs, monkeypatch, body):
    _, override = root_inputs
    override.write_text(body)
    if body == "unreadable":
        read = Path.read_text

        def denied(path, *args, **kwargs):
            if path == override:
                raise PermissionError("synthetic override denial")
            return read(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", denied)
    monkeypatch.setattr(mb, "build_snapshot_receipt", lambda *a, **k: pytest.fail("invalid override reached meter receipt"))
    with pytest.raises(mb.overrides.OverrideError):
        _root_command()


def test_explicit_pool_paths_bypass_malformed_override_and_root(
    tmp_path, root_inputs, monkeypatch, capsys
):
    from unittest.mock import Mock

    _, override = root_inputs
    override.write_text("{invalid")
    config, manual = _root_artifacts(tmp_path / "explicit")
    loader = Mock(wraps=mb.overrides.load_skill_overrides)
    resolver = Mock(wraps=mb.harness_root.resolve)
    monkeypatch.setattr(mb.overrides, "load_skill_overrides", loader)
    monkeypatch.setattr(mb.harness_root, "resolve", resolver)
    assert _root_command(["--pool-config", str(config), "--pool-manual", str(manual)]) == 0
    _assert_root_artifacts(capsys.readouterr().out)
    assert loader.call_count == 0, "explicit paths must bypass external overrides"
    assert resolver.call_count == 0, "explicit paths must bypass root resolution"


@pytest.mark.parametrize("explicit", ["config", "manual"])
@pytest.mark.parametrize("has_root", [False, True])
def test_one_explicit_pool_path_still_resolves_root(
    tmp_path, root_inputs, monkeypatch, capsys, explicit, has_root
):
    from unittest.mock import Mock

    root = tmp_path / "root"
    config, manual = _root_artifacts(root)
    if has_root:
        monkeypatch.setenv("HARNESS_ROOT", str(root))
    resolver = Mock(wraps=mb.harness_root.resolve)
    monkeypatch.setattr(mb.harness_root, "resolve", resolver)
    args = ["--pool-config", str(config)] if explicit == "config" else ["--pool-manual", str(manual)]
    rc = _root_command(args)
    assert resolver.call_count == 1, "one missing path must resolve the root"
    assert rc == (2 if not has_root and explicit == "manual" else 0)
    output = capsys.readouterr()
    if has_root:
        _assert_root_artifacts(output.out)
    elif explicit == "config":
        assert "Manual ledger:" not in output.out
    else:
        assert "no root is configured" in output.err


def test_command_auto_loads_harness_manual_ledger(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    _manual_path(tmp_path, {"banked_reset": [{"pool": "xai-grok", "as_of": "2026-09-20"}]})
    mb._main(
        [],
        anthropic_reader=lambda **_kwargs: _spend_down_reading(),
        omp_usage_reader=lambda: mb.OmpUsageSample("", "fixture"),
        now=lambda: SNAPSHOT,
    )
    assert (
        "Manual ledger: xai-grok banked_reset: available (as of 2026-09-20)."
        in capsys.readouterr().out
    ), "the harness-root ledger must load without --pool-manual"


def test_command_bad_harness_policy_reports_once_and_uses_defaults(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    (tmp_path / "pool-config.json").write_text("{invalid", encoding="utf-8")
    mb._main(
        [],
        anthropic_reader=lambda **_kwargs: _spend_down_reading(),
        omp_usage_reader=lambda: mb.OmpUsageSample(_grok_underused(), "fixture"),
        now=lambda: SNAPSHOT,
    )
    output = capsys.readouterr().out
    assert output.count("Pool config UNAVAILABLE") == 1
    assert "using the baseline" in output
    assert not any(line.startswith("SPEND:") for line in output.splitlines())


def test_declared_windows_skip_an_api_pool_that_declares_none():
    from types import SimpleNamespace

    config = SimpleNamespace(pools=(
        SimpleNamespace(id="quota-pool", windows=("5h", "7d")),
        SimpleNamespace(id="api-pool", windows=()),
    ))
    specs = mb.declared_windows(config)
    assert [(spec.pool_id, spec.label) for spec in specs] == [
        ("quota-pool", "5h"),
        ("quota-pool", "7d"),
    ], "an api pool has no windows to assess and must not stop the meter board loading"


# ---------------------------------------------------------------------------
# One-plan installs: the runway board assesses only the pools the person has
# ---------------------------------------------------------------------------

POOL_CONFIG_FIXTURES = (
    Path(__file__).resolve().parents[3] / "skills" / "_lib" / "tests" / "fixtures" / "pool_config_toolkit"
)
ABSENT_FROM_OMP_SAMPLE = "window is absent from the secondary usage sample"


@pytest.mark.parametrize(
    "fixture, enabled, reading, omp_text, windows",
    [
        (
            "claude-only.json",
            {"claude"},
            lambda: _frozen_reading("healthy"),
            None,
            {("claude", "5h"), ("claude", "7d"), ("claude", "fable-weekly")},
        ),
        (
            "codex-only.json",
            {"openai-codex"},
            lambda: _unavailable_reading(refusal="not_sampled", detail="not sampled"),
            OMP_USAGE_FIXTURE.read_text(encoding="utf-8"),
            {("openai-codex", "7d")},
        ),
    ],
    ids=["claude-only", "codex-only"],
)
def test_runway_assessment_skips_disabled_pools(fixture, enabled, reading, omp_text, windows):
    config = mb.pool_config.load_pool_config(POOL_CONFIG_FIXTURES / fixture, model_selection_guard=mb.MODEL_SELECTION_PATH)
    assert {p.id for p in config.pools if p.id not in config.disabled_pools} == enabled

    assessments = mb.assess_declared_pools(reading(), omp_text, enabled_pools=enabled, windows=_windows())

    assert {(item.pool_id, item.label) for item in assessments} == windows
    assert not [item for item in assessments if item.detail == ABSENT_FROM_OMP_SAMPLE], (
        "a window of an enabled pool was absent from the sample, or a disabled pool was assessed"
    )
    if fixture == "codex-only.json":
        (only,) = assessments
        assert only.status != au.UNAVAILABLE, "the codex window is in the sample and must be read"


def test_runway_assessment_without_enabled_pools_is_unchanged():
    reading = _frozen_reading("healthy")
    assessments = mb.assess_declared_pools(reading, None, windows=_windows())

    assert {(item.pool_id, item.label) for item in assessments} == {
        (spec.pool_id, spec.label) for spec in _windows()
    }
    omp = [item for item in assessments if item.pool_id != "claude"]
    assert omp and all(
        item.status == au.UNAVAILABLE and item.detail == ABSENT_FROM_OMP_SAMPLE for item in omp
    )
    assert mb.assess_declared_pools(reading, None, enabled_pools=None, windows=_windows()) == assessments


def _run_main(tmp_path, monkeypatch, capsys, fixture):
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    config_path = tmp_path / "pool-config.json"
    if fixture is not None:
        config_path.write_text(
            (POOL_CONFIG_FIXTURES / fixture).read_text(encoding="utf-8"), encoding="utf-8"
        )
    rc = mb._main(
        [],
        anthropic_reader=lambda **_kwargs: _frozen_reading("healthy"),
        omp_usage_reader=lambda: mb.OmpUsageSample("", "fixture"),
        now=lambda: datetime(2026, 9, 20, 23, 15, tzinfo=timezone.utc),
    )
    assert rc == 0
    return capsys.readouterr().out


def test_meter_board_codex_only_keeps_the_posture_line(tmp_path, monkeypatch, capsys):
    unconfigured = _run_main(tmp_path, monkeypatch, capsys, None)
    output = _run_main(tmp_path, monkeypatch, capsys, "codex-only.json")

    def posture(text):
        (line,) = [line for line in text.splitlines() if line.startswith("Posture (meter board):")]
        return line

    assert posture(output) == posture(unconfigured)
    assert posture(output).startswith("Posture (meter board): NORMAL — Claude 7d binding window"), (
        "a healthy Claude reading must not turn UNAVAILABLE because only codex is enabled"
    )
    for pool_id, label in mb.POOL_LABELS.items():
        if pool_id != "openai-codex":
            runway = [line for line in output.splitlines() if line.startswith("Runway:")]
            assert not [line for line in runway if label in line], (
                f"{label} is not an enabled pool but a runway line names it"
            )


def test_meter_board_caller_passes_the_enabled_pools(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    (tmp_path / "pool-config.json").write_text(
        (POOL_CONFIG_FIXTURES / "claude-only.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    rc = mb._main(
        [],
        anthropic_reader=lambda **_kwargs: _frozen_reading("healthy"),
        omp_usage_reader=lambda: mb.OmpUsageSample("", "fixture"),
        now=lambda: datetime(2026, 9, 20, 23, 15, tzinfo=timezone.utc),
    )
    output = capsys.readouterr().out

    assert rc == 0
    assert "Runway: Claude " in output, "the Claude windows render"
    assert "Pool config UNAVAILABLE" not in output
    for pool_id, label in mb.POOL_LABELS.items():
        if pool_id != "claude":
            assert label not in output, f"{label} is not an enabled pool but the board names it"


def test_stale_manual_ledger_entries_for_a_retired_pool_print_no_line(tmp_path):
    path = _manual_path(
        tmp_path,
        {
            "banked_reset": [{"pool": "opencode-go", "as_of": "2026-09-20"}],
            "model_pools": [
                {
                    "pool": "opencode-go",
                    "model": "glm-5.3-flash",
                    "window": "7d",
                    "remaining_percent": 80,
                    "resets_at": "2026-09-22T06:00:00Z",
                    "as_of": "2026-09-20",
                },
                {
                    "pool": "xai-grok",
                    "model": "grok-4.6",
                    "window": "7d",
                    "remaining_percent": 80,
                    "resets_at": "2026-09-22T06:00:00Z",
                    "as_of": "2026-09-20",
                },
            ],
        },
    )
    receipt = mb.build_snapshot_receipt(
        _spend_down_reading(),
        omp_usage_text="",
        omp_usage_as_of="fixture",
        pool_config=mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH),
        manual_path=path,
        as_of=SNAPSHOT,
    )
    assert "opencode" not in receipt.text.lower(), (
        "a stale manual-ledger entry must not keep printing the retired opencode-go pool"
    )
    assert "Manual ledger: xai-grok grok-4.6 80% remaining of 7d" in receipt.text


# ---------------------------------------------------------------------------
# Fable weekly runway: the label matches by family prefix (METER-FABLE-RUNWAY-LABEL1)
# ---------------------------------------------------------------------------


def _fable_limit(display_name, *, active=True, percent=5.0, resets_at="2026-09-27T23:00:00Z"):
    return {
        "is_active": active,
        "scope": {"model": {"display_name": display_name}},
        "percent": percent,
        "resets_at": resets_at,
    }


def _fable_assessment(limits):
    reading = au.UsageReading(
        status="ok",
        checked_at="2026-09-21T00:00:00Z",
        raw={
            "five_hour": {"utilization": 10.0, "resets_at": "2026-09-21T02:30:00Z"},
            "seven_day": {"utilization": 40.0, "resets_at": "2026-09-24T07:00:00Z"},
            "limits": limits,
        },
    )
    return next(
        item
        for item in mb.assess_declared_pools(reading, "", windows=_windows())
        if item.pool_id == "claude" and item.label == "fable-weekly"
    )


@pytest.mark.parametrize(
    "label", ["Fable", "fable", "Fable 5.2", "Fable 5", "fable-5-2", "Fable-5.2-20261101"]
)
def test_fable_runway_matches_bare_and_versioned_labels_by_family_prefix(label):
    assessment = _fable_assessment([_fable_limit(label)])

    assert assessment.status == "tight", (
        f"the active Fable limit labelled {label!r} must give a runway, not UNAVAILABLE"
    )
    assert assessment.remaining_quota_share == Decimal("0.95"), (
        f"the {label!r} runway must read the entry's own utilization"
    )
    assert assessment.remaining_window_share == Decimal(167) / Decimal(168), (
        f"the {label!r} runway must read the entry's own reset time"
    )
    lines, _warning = mb.render_runway_assessment([assessment])
    assert any(
        "Claude fable-weekly" in line and "UNAVAILABLE" not in line for line in lines
    ), f"the board must print the {label!r} runway line"


@pytest.mark.parametrize("label", ["Fable", "Fable 5.2"])
def test_fable_runway_inactive_limit_still_prints_unavailable_by_name(label):
    assessment = _fable_assessment([_fable_limit(label, active=False)])

    assert assessment.status == mb.UNAVAILABLE, (
        f"an inactive {label!r} limit must stay UNAVAILABLE, never a runway"
    )
    lines, _warning = mb.render_runway_assessment([assessment])
    assert lines == [
        "Runway: Claude fable-weekly UNAVAILABLE — binding window unavailable; "
        "fable-weekly: Fable weekly limit is unavailable; non-blocking."
    ], f"the inactive {label!r} case must print UNAVAILABLE naming fable-weekly"


@pytest.mark.parametrize(
    "label", ["Sonnet", "Opus 5", "Fableton", "Fabled 5", "Mythos 5", "", None, 5]
)
def test_fable_runway_unmatched_label_is_never_folded_into_fable(label):
    assessment = _fable_assessment([_fable_limit(label)])

    assert assessment.status == mb.UNAVAILABLE, (
        f"an active limit labelled {label!r} is not Fable and must not give the Fable runway"
    )
    assert assessment.detail == "Fable weekly limit is unavailable", (
        "an unmatched label must print the Fable weekly limit as unavailable by name"
    )


def test_fable_runway_uses_the_active_versioned_entry_beside_an_inactive_bare_one():
    assessment = _fable_assessment(
        [_fable_limit("Fable", active=False, percent=90.0), _fable_limit("Fable 5.2", percent=5.0)]
    )

    assert assessment.status == "tight", "the active versioned entry must give the runway"
    assert assessment.remaining_quota_share == Decimal("0.95"), (
        "the runway must come from the active entry, not the inactive one"
    )


def test_fable_runway_binds_on_the_tighter_of_two_active_fable_entries():
    assessment = _fable_assessment(
        [_fable_limit("Fable 5.2", percent=5.0), _fable_limit("Fable", percent=60.0)]
    )

    assert assessment.remaining_quota_share == Decimal("0.4"), (
        "two active Fable entries must bind on the tighter runway"
    )


def test_fable_runway_malformed_entry_does_not_hide_a_valid_one():
    assessment = _fable_assessment(
        [_fable_limit("Fable 5.2", resets_at="not-a-time"), _fable_limit("Fable", percent=5.0)]
    )

    assert assessment.status == "tight", (
        "an unparseable reset on one Fable entry must not hide the valid entry"
    )


def test_fable_runway_out_of_range_entry_does_not_hide_a_valid_one():
    assessment = _fable_assessment(
        [_fable_limit("Fable 5.2", percent=150.0), _fable_limit("Fable", percent=5.0)]
    )

    assert assessment.status == "tight", (
        "an out-of-range utilization on one Fable entry must not hide the valid entry"
    )
    assert assessment.remaining_quota_share == Decimal("0.95"), (
        "the runway must come from the valid entry"
    )


def test_help_text_says_secondary_for_the_usage_half():
    result = subprocess.run(
        [sys.executable, str(Path(mb.__file__)), "--help"],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    text = " ".join(result.stdout.split())
    for wanted in (
        "Print one Claude + secondary usage snapshot with tight-runway status.",
        "path to a file holding this run's captured secondary usage text",
        "read the captured secondary usage text from stdin instead of sampling it",
        "the time a supplied secondary usage paste was captured; live sampling "
        "records its own UTC timestamp",
    ):
        assert wanted in text, text
    for gone in ("+ omp usage", "`omp usage`", "omp usage paste"):
        assert gone not in text, (gone, text)


# ---------------------------------------------------------------------------
# Pasted secondary usage flags
# ---------------------------------------------------------------------------

SECONDARY_PASTE = "Fixture Provider\n  weekly 7% used resets in 2d\n"


def _paste_main(argv, tmp_path, monkeypatch, stdin_text=None):
    import io
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    calls = []

    def live_reader():
        calls.append("live")
        return mb.OmpUsageSample("LIVE SAMPLE", "live-stamp")

    if stdin_text is not None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_text))
    rc = mb._main(
        argv,
        anthropic_reader=lambda **_kwargs: _frozen_reading("healthy"),
        omp_usage_reader=live_reader,
        notifier=FakeNotifier(),
    )
    return rc, calls


@pytest.mark.parametrize("source", ["file", "stdin"])
def test_secondary_usage_flags_are_read(source, tmp_path, monkeypatch, capsys):
    stamp = "2026-12-09T05:00:00Z"
    if source == "file":
        paste = tmp_path / "paste.txt"
        paste.write_text(SECONDARY_PASTE, encoding="utf-8")
        argv = ["--secondary-usage-file", str(paste), "--secondary-usage-as-of", stamp]
        stdin_text = None
    else:
        argv = ["--secondary-usage-stdin", "--secondary-usage-as-of", stamp]
        stdin_text = SECONDARY_PASTE

    rc, calls = _paste_main(argv, tmp_path, monkeypatch, stdin_text)
    output = capsys.readouterr().out

    assert rc == 0
    assert calls == [], "a supplied paste must replace the live sample"
    assert f"secondary usage pools (pasted verbatim, as of {stamp}):" in output
    assert "\n  Fixture Provider\n    weekly 7% used resets in 2d" in output
    assert "LIVE SAMPLE" not in output


@pytest.mark.parametrize(
    "argv",
    [["--omp-usage-file", "paste.txt"], ["--omp-usage-stdin"], ["--omp-usage-as-of", "x"]],
    ids=["file", "stdin", "as-of"],
)
def test_old_secondary_usage_flags_have_no_alias(argv, tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as caught:
        _paste_main(argv, tmp_path, monkeypatch)
    assert caught.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err
