"""anthropic_usage.py — the Claude plan meter.

Seams under test:

  active_limits / scoped_model_name / scalars / format_board  pure
                           formatting over an already-read payload
  run(usage_file=...)      a supplied usage JSON file
  load_live_reader()       the optional live reader, loaded by path: absent
                           here, or a stand-in written by the test
  _main(argv)              the CLI seam

The payload shape below is the one `anthropic_usage.py`'s own docstring states:
`five_hour`/`seven_day` utilization + `resets_at`; `limits[]` carrying
`session` (`is_active: true`), `weekly_all` (`is_active: false`), and
`weekly_scoped` (`is_active: true`, `scope.model.display_name` "Fable").

No test in this module reads a login or opens a socket.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import pytest

import anthropic_usage as au


MEASURED_PAYLOAD = {
    "five_hour": {
        "utilization": 40.0,
        "resets_at": "2026-09-21T02:50:00+00:00",
        "limit_dollars": None,
        "used_dollars": None,
        "remaining_dollars": None,
        "locked_reason": None,
    },
    "seven_day": {
        "utilization": 13.0,
        "resets_at": "2026-09-25T00:00:00+00:00",
        "limit_dollars": None,
        "used_dollars": None,
        "remaining_dollars": None,
        "locked_reason": None,
    },
    "seven_day_opus": None,
    "limits": [
        {
            "kind": "session",
            "group": "g1",
            "percent": 42,
            "severity": "warn",
            "resets_at": "2026-09-21T02:50:00+00:00",
            "scope": {},
            "is_active": True,
        },
        {
            "kind": "weekly_all",
            "group": "g2",
            "percent": 14,
            "severity": "warn",
            "resets_at": "2026-09-25T00:00:00+00:00",
            "is_active": False,
            "scope": {},
        },
        {
            "kind": "weekly_scoped",
            "group": "g3",
            "percent": 18,
            "severity": "warn",
            "resets_at": "2026-09-25T00:00:00+00:00",
            "scope": {"model": {"display_name": "Fable"}},
            "is_active": True,
        },
    ],
    "extra_usage": {
        "is_enabled": False,
        "monthly_limit": None,
        "used_credits": None,
        "utilization": None,
    },
    "some_unrelated_feature_flag": True,
}


# ---------------------------------------------------------------------------
# Happy path, including the active weekly_scoped/model-scope shape
# ---------------------------------------------------------------------------


def test_active_limits_includes_session_and_weekly_scoped_only():
    limits = au.active_limits(MEASURED_PAYLOAD)
    kinds = {entry["kind"] for entry in limits}
    assert kinds == {"session", "weekly_scoped"}


def test_is_active_false_entries_omitted_from_active_list():
    limits = au.active_limits(MEASURED_PAYLOAD)
    assert all(entry["kind"] != "weekly_all" for entry in limits)


def test_scoped_model_name_reads_display_name_for_weekly_scoped():
    limits = {entry["kind"]: entry for entry in au.active_limits(MEASURED_PAYLOAD)}
    assert au.scoped_model_name(limits["weekly_scoped"]) == "Fable"
    assert au.scoped_model_name(limits["session"]) is None


def test_format_board_names_active_limits_with_scoped_model():
    board = au.format_board(MEASURED_PAYLOAD, "2026-09-20T23:15:00Z")
    assert "5h: 40.0% (resets 2026-09-21T02:50:00+00:00)" in board
    assert "7d: 13.0% (resets 2026-09-25T00:00:00+00:00)" in board
    assert "limit session: 42%" in board
    assert "limit weekly_scoped [Fable]: 18%" in board
    assert "weekly_all" not in board


# ---------------------------------------------------------------------------
# A supplied usage file
# ---------------------------------------------------------------------------


def _no_live_reader_call(monkeypatch):
    monkeypatch.setattr(au, "load_live_reader", lambda: pytest.fail("a supplied file reached the live reader"))


def _supplied(tmp_path, text):
    path = tmp_path / "usage.json"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_supplied_file_is_read_and_stamped_with_its_own_time(tmp_path, monkeypatch):
    _no_live_reader_call(monkeypatch)
    path = _supplied(tmp_path, json.dumps(MEASURED_PAYLOAD))
    written = datetime(2026, 9, 20, 23, 15, tzinfo=timezone.utc).timestamp()
    os.utime(path, (written, written))
    reading = au.run(usage_file=str(path), cache_path=tmp_path / "cache.json")
    assert reading.ok
    assert reading.raw == MEASURED_PAYLOAD
    assert reading.checked_at == "2026-09-20T23:15:00Z", "the file's age must not read as fresh"
    assert not (tmp_path / "cache.json").exists(), "a supplied file is never cached as a live reading"


@pytest.mark.parametrize("shape", ["absent", "directory", "device", "not-utf8"])
def test_a_file_that_cannot_be_read_is_unavailable_by_name(tmp_path, monkeypatch, shape):
    _no_live_reader_call(monkeypatch)
    path = tmp_path / "usage.json"
    if shape == "directory":
        path.mkdir()
    elif shape == "device":
        path = os.devnull
    elif shape == "not-utf8":
        path.write_bytes(b"\xff\xfe{}")
    reading = au.run(usage_file=str(path), cache_path=tmp_path / "cache.json")
    assert reading.status == au.UNAVAILABLE
    assert reading.refusal == au.REFUSAL_FILE_UNREADABLE
    assert reading.raw is None


@pytest.mark.parametrize(
    # A million levels: recent interpreters parse 100,000 before giving up on the text itself.
    "text", ["not json{{{", "[1, 2, 3]", "[" * 1_000_000], ids=["not-json", "json-list", "too-deep"]
)
def test_a_file_that_does_not_parse_is_unavailable_by_name(tmp_path, monkeypatch, text):
    _no_live_reader_call(monkeypatch)
    reading = au.run(usage_file=str(_supplied(tmp_path, text)), cache_path=tmp_path / "cache.json")
    assert reading.status == au.UNAVAILABLE
    assert reading.refusal == au.REFUSAL_UNPARSEABLE
    assert reading.raw is None


def test_a_failed_file_read_reports_the_age_of_the_last_cached_reading(tmp_path):
    au.save_cache(tmp_path / "cache.json", MEASURED_PAYLOAD, "2026-09-19T10:00:00Z")
    reading = au.run(usage_file=str(tmp_path / "absent.json"), cache_path=tmp_path / "cache.json")
    assert reading.last_reading_age == "2026-09-19T10:00:00Z"


def test_cli_reads_a_supplied_file(tmp_path, monkeypatch, capsys):
    _no_live_reader_call(monkeypatch)
    path = _supplied(tmp_path, json.dumps(MEASURED_PAYLOAD))
    rc = au._main(["--json", "--usage-file", str(path), "--cache-file", str(tmp_path / "cache.json")])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["five_hour"]["utilization"] == 40.0


def test_cli_names_the_refusal_for_an_absent_supplied_file(tmp_path, monkeypatch, capsys):
    _no_live_reader_call(monkeypatch)
    rc = au._main([
        "--usage-file", str(tmp_path / "absent.json"), "--cache-file", str(tmp_path / "cache.json"),
    ])
    assert rc == 1
    assert au.REFUSAL_FILE_UNREADABLE in capsys.readouterr().out


# ---------------------------------------------------------------------------
# The live reader is optional
# ---------------------------------------------------------------------------


def test_without_a_live_reader_or_a_file_the_reading_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(au, "LIVE_READER_PATH", tmp_path / "absent_reader.py")
    reading = au.run(cache_path=tmp_path / "cache.json")
    assert reading.status == au.UNAVAILABLE
    assert reading.refusal == au.REFUSAL_NO_LIVE_READER
    assert reading.raw is None
    assert reading.last_reading_age == "unknown"
    assert not (tmp_path / "cache.json").exists()


STAND_IN_READER = """\
def read_usage(token_command=None, timeout=None, *, now=None, **options):
    if token_command == "refuse":
        raise usage.UsageUnavailable(usage.REFUSAL_UNAUTHORIZED, "stand-in refusal")
    return {"seen": [token_command, timeout, sorted(options)]}
"""


@pytest.fixture()
def stand_in_reader(tmp_path, monkeypatch):
    path = tmp_path / "stand_in_reader.py"
    path.write_text(STAND_IN_READER, encoding="utf-8")
    monkeypatch.setattr(au, "LIVE_READER_PATH", path)


@pytest.mark.usefixtures("stand_in_reader")
def test_a_present_live_reader_gets_the_callers_arguments_and_is_cached(tmp_path):
    reading = au.run("login-command", 7, cache_path=tmp_path / "cache.json", http_get=None)
    assert reading.ok, reading.detail
    assert reading.raw == {"seen": ["login-command", 7, ["http_get"]]}
    assert json.loads((tmp_path / "cache.json").read_text())["checked_at"] == reading.checked_at


@pytest.mark.usefixtures("stand_in_reader")
def test_a_live_readers_refusal_is_a_named_unavailable_reading(tmp_path):
    reading = au.run("refuse", cache_path=tmp_path / "cache.json")
    assert reading.status == au.UNAVAILABLE
    assert reading.refusal == au.REFUSAL_UNAUTHORIZED
    assert reading.detail == "stand-in refusal"


# ---------------------------------------------------------------------------
# CLI output
# ---------------------------------------------------------------------------


def test_cli_401_exits_nonzero_and_names_refusal(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(
        au,
        "run",
        lambda **kwargs: au.UsageReading(
            status=au.UNAVAILABLE,
            checked_at="2026-09-20T23:15:00Z",
            refusal=au.REFUSAL_UNAUTHORIZED,
            detail="401 from the usage endpoint: HTTP 401",
            last_reading_age="unknown",
        ),
    )
    rc = au._main(["--cache-file", str(tmp_path / "cache.json")])
    out = capsys.readouterr().out
    assert rc == 1
    assert au.UNAVAILABLE in out
    assert au.REFUSAL_UNAUTHORIZED in out
    assert "0%" not in out
    assert out.strip() != "0"


# ---------------------------------------------------------------------------
# A body missing `limits` -> handled, not a traceback
# ---------------------------------------------------------------------------


def test_missing_limits_key_handled_not_a_crash():
    payload = {"five_hour": {"utilization": 40.0, "resets_at": "r"}, "seven_day": None}
    assert au.active_limits(payload) == []
    board = au.format_board(payload, "2026-09-20T23:15:00Z")
    assert "limits: none active" in board
    assert "5h: 40.0%" in board
    assert "7d: " + au.UNAVAILABLE in board


def test_limits_present_but_not_a_list_handled_not_a_crash():
    payload = {"limits": "not-a-list"}
    assert au.active_limits(payload) == []


# ---------------------------------------------------------------------------
# --json keys
# ---------------------------------------------------------------------------


def test_cli_json_success_keys(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(
        au,
        "run",
        lambda **kwargs: au.UsageReading(
            status="ok", checked_at="2026-09-20T23:15:00Z", raw=MEASURED_PAYLOAD
        ),
    )
    rc = au._main(["--json", "--cache-file", str(tmp_path / "cache.json")])
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    assert payload["status"] == "ok"
    assert payload["checked_at"] == "2026-09-20T23:15:00Z"
    assert payload["five_hour"]["utilization"] == 40.0
    assert payload["seven_day"]["utilization"] == 13.0
    assert payload["seven_day_opus"] is None
    assert payload["extra_usage"]["is_enabled"] is False
    assert "some_unrelated_feature_flag" not in payload
    kinds = {entry["kind"] for entry in payload["active_limits"]}
    assert kinds == {"session", "weekly_scoped"}


def test_cli_json_failure_keys(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(
        au,
        "run",
        lambda **kwargs: au.UsageReading(
            status=au.UNAVAILABLE,
            checked_at="2026-09-20T23:15:00Z",
            refusal=au.REFUSAL_NETWORK,
            detail="usage endpoint request failed: network error: timed out",
            last_reading_age="2026-09-19T10:00:00Z",
        ),
    )
    rc = au._main(["--json", "--cache-file", str(tmp_path / "cache.json")])
    out = capsys.readouterr().out
    assert rc == 1
    payload = json.loads(out)
    assert payload["status"] == au.UNAVAILABLE
    assert payload["refusal"] == au.REFUSAL_NETWORK
    assert payload["last_reading_age"] == "2026-09-19T10:00:00Z"


def test_cli_board_success_prints_text_not_json(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(
        au,
        "run",
        lambda **kwargs: au.UsageReading(
            status="ok", checked_at="2026-09-20T23:15:00Z", raw=MEASURED_PAYLOAD
        ),
    )
    rc = au._main(["--cache-file", str(tmp_path / "cache.json")])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Claude plan meter" in out
    with pytest.raises(json.JSONDecodeError):
        json.loads(out)


# ---------------------------------------------------------------------------
# A missing/None percent renders bare UNAVAILABLE, never "UNAVAILABLE%"
# ---------------------------------------------------------------------------


def test_format_board_missing_percent_has_no_percent_sign():
    payload = {
        "limits": [
            {"kind": "session", "percent": None, "resets_at": "r", "is_active": True, "scope": {}},
        ]
    }
    board = au.format_board(payload, "2026-09-20T23:15:00Z")
    assert f"limit session: {au.UNAVAILABLE} (resets r)" in board
    assert f"{au.UNAVAILABLE}%" not in board
