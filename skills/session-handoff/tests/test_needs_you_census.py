"""Open-ask census against a synthetic needs-you fixture.

Hand count at --now 2026-10-07T12:00:00Z on tests/fixtures/needs_you_census.md:

  open (no resolved: line, under ## Open asks, parseable added:):
    NY-7  added 2026-07-11  88d
    NY-1  added 2026-08-01  67d
    NY-6  added 2026-09-01  36d
    NY-9  added 2026-09-15  22d
    NY-8  added 2026-09-16  21d
    NY-2  added 2026-10-05   2d
    NY-3  added 2026-10-07   0d
  open_count = 7
  oldest = NY-7 (88d)
  over_21d = NY-7, NY-1, NY-6, NY-9   (21d is not older than 21)
  due_24h (no reminder state) = NY-7, NY-1, NY-6, NY-9, NY-8, NY-2
  excluded: NY-4 (resolved: in Open asks), NY-100 (## Resolved),
            Held / Carried pointers, the intro ### NY-0 example
  malformed (reported, not counted): NY-5 missing added; ### Not-an-id
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import needs_you_census as nyc


FIXTURE = Path(__file__).parent / "fixtures" / "needs_you_census.md"
NOW = "2026-10-07T12:00:00Z"

# Hand count at NOW, written before the assertions so a mismatch is obvious.
HAND_OPEN = ["NY-7", "NY-1", "NY-6", "NY-9", "NY-8", "NY-2", "NY-3"]
HAND_OLDEST = ("NY-7", "2026-07-11", 88)
HAND_OVER_21D = ["NY-7", "NY-1", "NY-6", "NY-9"]
HAND_DUE_24H = ["NY-7", "NY-1", "NY-6", "NY-9", "NY-8", "NY-2"]
HAND_EXCLUDED = ["NY-4", "NY-100"]


def _cli(tmp_path: Path, extra: list[str], notifier: Path | None = None) -> tuple[int, str, str]:
    state = tmp_path / "state.json"
    argv = [str(FIXTURE), "--now", NOW, "--state-file", str(state), *extra]
    if notifier is not None:
        argv.extend(["--notifier", str(notifier)])
    import io
    from contextlib import redirect_stderr, redirect_stdout

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = nyc._main(argv)
    return code, out.getvalue(), err.getvalue()


def _stub_notifier(tmp_path: Path) -> Path:
    log = tmp_path / "notifier.log"
    script = tmp_path / "notifier.sh"
    script.write_text(
        "#!/bin/sh\n"
        f'log="{log}"\n'
        "printf 'ARGS:%s\\n' \"$*\" >> \"$log\"\n"
        "cat >> \"$log\"\n"
        "printf 'END\\n' >> \"$log\"\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def test_census_matches_hand_count():
    census = nyc.parse_needs_you(FIXTURE.read_text(encoding="utf-8"), nyc.parse_now(NOW))
    ids = [ask.ny_id for ask in census._oldest_first()]
    assert ids == HAND_OPEN, "open set must match the hand count in this file's docstring"
    assert census.open_count == 7
    oldest = census.oldest
    assert oldest is not None
    assert (oldest.ny_id, oldest.added.isoformat(), oldest.age_days) == HAND_OLDEST
    assert [ask.ny_id for ask in census.over_21d] == HAND_OVER_21D
    due = census.due_24h({"asks": {}})
    assert [ask.ny_id for ask in due] == HAND_DUE_24H
    counted = {ask.ny_id for ask in census.open_asks}
    for ny_id in HAND_EXCLUDED:
        assert ny_id not in counted


def test_resolved_items_are_excluded():
    census = nyc.parse_needs_you(FIXTURE.read_text(encoding="utf-8"), nyc.parse_now(NOW))
    counted = {ask.ny_id for ask in census.open_asks}
    assert "NY-4" not in counted
    assert "NY-100" not in counted


def _reopened_entry(*lifecycle: str) -> str:
    body = "".join(f"- {line}\n" for line in lifecycle)
    return (
        "## Open asks\n"
        "\n"
        "### NY-42 — reopen probe\n"
        "- added: 2026-09-01\n"
        "- key: reopen-probe\n"
        + body
    )


def test_resolved_then_reopened_is_open():
    census = nyc.parse_needs_you(
        _reopened_entry(
            "resolved: 2026-09-20 — closed in place",
            "reopened: 2026-09-25 — work resumed",
        ),
        nyc.parse_now(NOW),
    )
    assert [ask.ny_id for ask in census.open_asks] == ["NY-42"], (
        "a later reopened: line must put the entry back in the open count"
    )


def test_reopened_then_resolved_is_closed():
    census = nyc.parse_needs_you(
        _reopened_entry(
            "reopened: 2026-09-10 — work resumed",
            "resolved: 2026-09-20 — closed in place",
        ),
        nyc.parse_now(NOW),
    )
    assert census.open_asks == [], "a later resolved: line must close the entry"


def test_resolved_only_is_closed_and_neither_is_open():
    resolved = nyc.parse_needs_you(
        _reopened_entry("resolved: 2026-09-20 — closed in place"), nyc.parse_now(NOW)
    )
    assert resolved.open_asks == [], "resolved: with no later reopened: must close the entry"
    plain = nyc.parse_needs_you(_reopened_entry(), nyc.parse_now(NOW))
    assert [ask.ny_id for ask in plain.open_asks] == ["NY-42"]
    assert plain.open_count == 1


def test_resolved_reopened_resolved_is_closed():
    census = nyc.parse_needs_you(
        _reopened_entry(
            "resolved: 2026-09-05 — closed in place",
            "reopened: 2026-09-10 — work resumed",
            "resolved: 2026-09-20 — closed in place",
        ),
        nyc.parse_now(NOW),
    )
    assert census.open_asks == [], "the final resolved: line must close the entry"


def test_malformed_entry_is_reported_not_silently_dropped():
    census = nyc.parse_needs_you(FIXTURE.read_text(encoding="utf-8"), nyc.parse_now(NOW))
    reasons = [(item.ny_id, item.reason) for item in census.malformed]
    assert any(item.ny_id == "NY-5" and "added" in item.reason for item in census.malformed), reasons
    assert any(
        item.ny_id is None and "malformed heading" in item.reason for item in census.malformed
    ), reasons
    counted = {ask.ny_id for ask in census.open_asks}
    assert "NY-5" not in counted


def test_cli_json_matches_hand_count(tmp_path):
    code, out, err = _cli(tmp_path, ["--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["open_count"] == 7
    assert payload["oldest"]["id"] == "NY-7"
    assert payload["oldest"]["age_days"] == 88
    assert [item["id"] for item in payload["over_21d"]] == HAND_OVER_21D
    assert [item["id"] for item in payload["due_24h"]] == HAND_DUE_24H
    malformed_ids = {item["id"] for item in payload["malformed"]}
    assert "NY-5" in malformed_ids
    assert any(item["id"] is None for item in payload["malformed"])
    assert "NY-5" in err
    assert "malformed heading" in err


def test_remind_pings_exactly_once_per_24h(tmp_path):
    notifier = _stub_notifier(tmp_path)
    log = tmp_path / "notifier.log"
    state = tmp_path / "state.json"

    code, out, _err = _cli(tmp_path, ["--remind"], notifier)
    assert code == 0
    assert "reminded: NY-7, NY-1, NY-6, NY-9, NY-8, NY-2" in out
    first = log.read_text(encoding="utf-8")
    assert first.count("ARGS:") == 1
    assert "NY-7 — backdated added prefix" in first
    assert "NY-3" not in first
    recorded = json.loads(state.read_text(encoding="utf-8"))
    assert recorded["last_reminded_at"] == NOW
    assert recorded["asks"]["NY-7"] == NOW

    code, out, _err = _cli(tmp_path, ["--remind"], notifier)
    assert code == 0
    assert "already reminded within 24h; sending nothing" in out
    assert log.read_text(encoding="utf-8").count("ARGS:") == 1
    assert json.loads(state.read_text(encoding="utf-8"))["last_reminded_at"] == NOW


def test_ask_reminded_within_24h_is_not_listed_again(tmp_path):
    notifier = _stub_notifier(tmp_path)
    _cli(tmp_path, ["--remind"], notifier)
    code, out, _err = _cli(tmp_path, ["--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["due_24h"] == []
    assert payload["open_count"] == 7


def test_remind_after_24h_pings_again(tmp_path):
    notifier = _stub_notifier(tmp_path)
    log = tmp_path / "notifier.log"
    _cli(tmp_path, ["--remind"], notifier)
    later = "2026-10-08T12:00:01Z"
    state = tmp_path / "state.json"
    argv = [
        str(FIXTURE),
        "--now",
        later,
        "--state-file",
        str(state),
        "--remind",
        "--notifier",
        str(notifier),
    ]
    import io
    from contextlib import redirect_stderr, redirect_stdout

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = nyc._main(argv)
    assert code == 0
    assert "reminded:" in out.getvalue()
    assert log.read_text(encoding="utf-8").count("ARGS:") == 2


def test_held_and_carried_and_intro_example_are_not_asks():
    census = nyc.parse_needs_you(FIXTURE.read_text(encoding="utf-8"), nyc.parse_now(NOW))
    counted = {ask.ny_id for ask in census.open_asks}
    assert "NY-0" not in counted
    keys = {ask.key for ask in census.open_asks}
    assert "held-pointer" not in keys
    assert "carried-pointer" not in keys


def test_exactly_21_days_is_not_over_21():
    census = nyc.parse_needs_you(FIXTURE.read_text(encoding="utf-8"), nyc.parse_now(NOW))
    over = {ask.ny_id for ask in census.over_21d}
    assert "NY-8" not in over
    assert "NY-9" in over
    ages = {ask.ny_id: ask.age_days for ask in census.open_asks}
    assert ages["NY-8"] == 21
    assert ages["NY-9"] == 22


def test_missing_file_exits_2(tmp_path):
    argv = [str(tmp_path / "nope.md"), "--now", NOW]
    import io
    from contextlib import redirect_stderr, redirect_stdout

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = nyc._main(argv)
    assert code == 2
    assert "not a file" in err.getvalue()


def test_open_asks_section_stops_at_any_level_two_heading():
    text = (
        "## Open asks\n"
        "\n"
        "### NY-1 — kept\n"
        "- added: 2026-08-01\n"
        "- key: kept\n"
        "\n"
        "## Notes\n"
        "\n"
        "### NY-2 — later unrelated section\n"
        "- added: 2026-08-01\n"
        "- key: notes\n"
    )
    census = nyc.parse_needs_you(text, nyc.parse_now(NOW))
    assert [ask.ny_id for ask in census.open_asks] == ["NY-1"], (
        "asks under a later ## heading must not count as open"
    )


def test_failed_ping_records_no_reminder(tmp_path):
    script = tmp_path / "notifier.sh"
    script.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    state = tmp_path / "state.json"
    argv = [
        str(FIXTURE),
        "--now",
        NOW,
        "--state-file",
        str(state),
        "--remind",
        "--notifier",
        str(script),
    ]
    try:
        code = nyc._main(argv)
    except SystemExit as exc:
        assert "notifier failed" in str(exc)
        assert "exit 3" in str(exc)
        code = 1
    else:
        raise AssertionError(f"expected notifier failure, got rc={code}")
    assert code == 1
    assert not state.exists(), "a failed ping must not write reminder state"


def test_exactly_24h_since_last_ping_is_due_again():
    now = nyc.parse_now("2026-10-08T12:00:00Z")
    just_under = nyc.parse_now("2026-10-08T11:59:59Z")
    state = {"last_reminded_at": "2026-10-07T12:00:00Z"}
    assert nyc.pinged_within_24h(state, now) is False, (
        "exactly 24h must be outside the window so a ping is allowed"
    )
    assert nyc.pinged_within_24h(state, just_under) is True


def test_relative_slash_notifier_runs_from_cwd(tmp_path, monkeypatch):
    notifier = _stub_notifier(tmp_path)
    monkeypatch.chdir(tmp_path)
    argv = [
        str(FIXTURE),
        "--now",
        NOW,
        "--state-file",
        str(tmp_path / "state.json"),
        "--remind",
        "--notifier",
        "./notifier.sh",
    ]
    import io
    from contextlib import redirect_stderr, redirect_stdout

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = nyc._main(argv)
    assert code == 0, err.getvalue()
    log = (tmp_path / "notifier.log").read_text(encoding="utf-8")
    assert log.count("ARGS:") == 1
    assert notifier.exists()


def test_concurrent_remind_sends_exactly_one_ping(tmp_path):
    log = tmp_path / "notifier.log"
    script = tmp_path / "slow.sh"
    script.write_text(
        "#!/bin/sh\n"
        "sleep 1\n"
        f'log="{log}"\n'
        "printf 'ARGS:%s\\n' \"$*\" >> \"$log\"\n"
        "cat >> \"$log\"\n"
        "printf 'END\\n' >> \"$log\"\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    state = tmp_path / "state.json"
    cmd = [
        sys.executable,
        str(Path(nyc.__file__).resolve()),
        str(FIXTURE),
        "--now",
        NOW,
        "--state-file",
        str(state),
        "--remind",
        "--notifier",
        str(script),
    ]
    first = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    second = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out1, err1 = first.communicate(timeout=30)
    out2, err2 = second.communicate(timeout=30)
    assert first.returncode == 0, err1
    assert second.returncode == 0, err2
    assert log.read_text(encoding="utf-8").count("ARGS:") == 1, (out1, out2)
    combined = out1 + out2
    assert combined.count("reminded:") == 1
    assert "already reminded within 24h; sending nothing" in combined


@pytest.mark.parametrize("configured", [None, ""])
@pytest.mark.parametrize("existing_state", [False, True])
def test_unconfigured_reminder_leaves_state_unchanged(tmp_path, monkeypatch, configured, existing_state):
    for name in ("NEEDS_YOU_CENSUS_NOTIFIER", "OWNER_NOTIFY_CMD"):
        monkeypatch.delenv(name, raising=False)
        if configured is not None:
            monkeypatch.setenv(name, configured)
    state = tmp_path / "state.json"
    before = '{"last_reminded_at": null, "asks": {"NY-99": "2026-09-01T00:00:00Z"}}\n'
    if existing_state:
        state.write_text(before, encoding="utf-8")

    def unexpected_send(*args):
        raise AssertionError("an unconfigured reminder must not send")

    with monkeypatch.context() as isolated:
        isolated.setattr(nyc, "send_reminder", unexpected_send)
        code, out, err = _cli(tmp_path, ["--remind"])
    assert code == 0
    assert "needs_you_census: no owner notifier configured; reminder skipped" in err.splitlines()
    assert "reminded:" not in out
    assert (state.read_text(encoding="utf-8") if state.exists() else None) == (
        before if existing_state else None
    ), "an unconfigured reminder must leave state unchanged"

    monkeypatch.setenv("OWNER_NOTIFY_CMD", str(_stub_notifier(tmp_path)))
    assert _cli(tmp_path, ["--remind"])[0] == 0
    assert json.loads(state.read_text())["last_reminded_at"] == NOW


@pytest.mark.parametrize("selection", ["shared", "own", "explicit", "bare"])
def test_notifier_resolution_runs_selected_command(tmp_path, monkeypatch, selection):
    notifier = _stub_notifier(tmp_path)
    missing = str(tmp_path / "must-not-run")
    monkeypatch.delenv("NEEDS_YOU_CENSUS_NOTIFIER", raising=False)
    monkeypatch.setenv("OWNER_NOTIFY_CMD", str(notifier))
    extra = ["--remind"]
    if selection == "own":
        monkeypatch.setenv("NEEDS_YOU_CENSUS_NOTIFIER", str(notifier))
        monkeypatch.setenv("OWNER_NOTIFY_CMD", missing)
    elif selection == "explicit":
        monkeypatch.setenv("NEEDS_YOU_CENSUS_NOTIFIER", missing)
        monkeypatch.setenv("OWNER_NOTIFY_CMD", missing)
        extra += ["--notifier", str(notifier)]
    elif selection == "bare":
        monkeypatch.setenv("NEEDS_YOU_CENSUS_NOTIFIER", "")
        monkeypatch.setenv("OWNER_NOTIFY_CMD", notifier.name)
        monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
        extra += ["--notifier", ""]
    code, _out, _err = _cli(tmp_path, extra)
    assert code == 0
    census = nyc.parse_needs_you(FIXTURE.read_text(), nyc.parse_now(NOW))
    detail = "".join(nyc._ask_line(ask) + "\n" for ask in census.due_24h({"asks": {}}))
    assert (tmp_path / "notifier.log").read_text() == (
        "ARGS:6 open ask(s) older than 24h --source needs-you-census\n" + detail + "END\n"
    )
