"""packet_writer.py --scratch: the rail that flags a lane pick made against pool guidance.

The guidance is real ledger guidance (``record_guidance`` into a scratch
ledger); the pick records come from ``scripts/lane_pick.py`` reading it, with
the two meter readers injected the way ``meter_board`` injects them. Nothing
here touches a live meter, the keychain or the network.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
for sub in ("scripts", "skills/_lib", "scripts/lanes", "scripts/lanes/tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import anthropic_usage as au  # noqa: E402
import lane_pick  # noqa: E402
from ledger import guidance as guidance_lib  # noqa: E402
from ledger import open_ledger  # noqa: E402
from skills.orchestrate import packet_writer  # noqa: E402
from usage_engine_setup import (  # noqa: E402
    _configured_usage_engine,
    isolated_environment,
    real_engine,
)

NOW = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
PACKET = "# handoff-1.txt\n## § 0 Rules\nSTART: AA1\n\n## § 3 Lanes\n\n## § 4 DONE\n"


def omp_usage(codex_used, grok_used="20.0"):
    return (
        "Usage · fetched 2s ago\n"
        "Openai Codex — 1 account\n"
        f"  7 days  {codex_used}% used · resets in 3d\n"
        "Xai Oauth — 1 account\n"
        f"  7 days  {grok_used}% used · resets in 3d\n"
    )


class Meters:
    """The two reader boundaries, frozen."""

    def __init__(self, omp_text):
        self.omp_text = omp_text

    def claude(self):
        return au.UsageReading(status="ok", checked_at="2026-10-19T12:00:00Z", raw={
            "five_hour": {"utilization": 10.0, "resets_at": "2026-10-19T14:00:00Z"},
            "seven_day": {"utilization": 10.0, "resets_at": "2026-10-24T12:00:00Z"},
            "limits": [],
        })

    def omp(self):
        return lane_pick.meter_board.OmpUsageSample(text=self.omp_text, checked_at="2026-10-19T12:00:00Z")


def stage(tmp_path, pool="openai-codex", direction="burn"):
    db = tmp_path / "state" / "ledger.db"
    db.parent.mkdir(exist_ok=True)
    lg = open_ledger(db)
    guidance_lib.record_guidance(lg, harness="pytest", actor="tester", pool=pool,
                                 direction=direction, reason="reset friday",
                                 starts="2026-10-19", expires="2026-10-25")
    lg.close()
    return {"LEDGER_DB": str(db)}


def pick(tmp_path, env, omp_text, *, work_kind="mechanical_build", model="xai-oauth/grok-4.6",
         source="work-kind", launch=None):
    scratch = tmp_path / "scratch"
    meters = Meters(omp_text)
    rec = lane_pick.build_record(
        scratch_id="AA1", kind="build", round_="1", model=model, source=source,
        work_kind=work_kind, launch=launch, env=env, now=NOW,
        anthropic_reader=meters.claude, omp_usage_reader=meters.omp,
    )
    lane_pick.append_record(scratch, rec)
    return scratch


def run_rail(tmp_path, scratch, capsys, *extra):
    packet = tmp_path / "handoff-1.txt"
    packet.write_text(PACKET, encoding="utf-8")
    prs = tmp_path / "prs.json"
    prs.write_text("[]", encoding="utf-8")
    code = packet_writer.main(["--packet", str(packet), "--prs-json", str(prs),
                               "--scratch", str(scratch), "--check", *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_a_pick_on_another_pool_while_a_burned_pool_has_quota_exits_nonzero(tmp_path, capsys):
    env = stage(tmp_path)
    scratch = pick(tmp_path, env, omp_usage(codex_used="20.0"))
    code, out, err = run_rail(tmp_path, scratch, capsys)
    assert code == 1, f"the rail must flag the pick: out={out!r} err={err!r}"
    assert "Found 1 lane pick defect(s)" in out
    assert "DEFECT: pick AA1 build r1" in out
    assert "xai-oauth/grok-4.6 (xai-grok)" in out
    assert "guidance guidance-openai-codex-burn" in out
    assert "openai-codex/gpt-6.1-sol qualified for work kind mechanical_build" in out


def test_the_same_pick_with_the_burned_pool_out_of_quota_is_clean(tmp_path, capsys):
    env = stage(tmp_path)
    scratch = pick(tmp_path, env, omp_usage(codex_used="100.0"))
    code, out, _ = run_rail(tmp_path, scratch, capsys)
    assert code == 0, out
    assert "none against pool guidance" in out


def test_the_same_pick_with_no_qualified_model_in_the_burned_pool_is_clean(tmp_path, capsys):
    # The docs work kind lists gemini flash, sol and sonnet: grok has quota but
    # nothing in its pool is qualified for the job.
    env = stage(tmp_path, pool="xai-grok")
    scratch = pick(tmp_path, env, omp_usage(codex_used="20.0"), work_kind="docs",
                   model="openai-codex/gpt-6.1-sol")
    code, out, _ = run_rail(tmp_path, scratch, capsys)
    assert code == 0, out


def test_the_same_pick_under_a_protect_item_is_clean(tmp_path, capsys):
    env = stage(tmp_path, direction="protect")
    scratch = pick(tmp_path, env, omp_usage(codex_used="20.0"))
    code, out, _ = run_rail(tmp_path, scratch, capsys)
    assert code == 0, out


def test_a_pick_on_the_burned_pool_is_clean(tmp_path, capsys):
    env = stage(tmp_path)
    scratch = pick(tmp_path, env, omp_usage(codex_used="20.0"), model="openai-codex/gpt-6.1-sol",
                   source="caller-pinned")
    code, out, _ = run_rail(tmp_path, scratch, capsys)
    assert code == 0, out


def test_a_pin_with_no_work_kind_has_no_job_to_qualify_so_it_is_clean(tmp_path, capsys):
    env = stage(tmp_path)
    scratch = pick(tmp_path, env, omp_usage(codex_used="20.0"), work_kind=None,
                   source="caller-pinned")
    code, out, _ = run_rail(tmp_path, scratch, capsys)
    assert code == 0, out


def test_a_malformed_log_fails_closed_by_name(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "lane-picks.jsonl").write_text("{broken\n", encoding="utf-8")
    code, out, err = run_rail(tmp_path, scratch, capsys)
    assert code == 2
    assert f"error: lane picks: {scratch / 'lane-picks.jsonl'}:1" in err
    assert "none against pool guidance" not in out


def test_a_malformed_log_is_an_error_even_without_check(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "lane-picks.jsonl").write_text("[]\n", encoding="utf-8")
    packet = tmp_path / "handoff-1.txt"
    packet.write_text(PACKET, encoding="utf-8")
    prs = tmp_path / "prs.json"
    prs.write_text("[]", encoding="utf-8")
    assert packet_writer.main(["--packet", str(packet), "--prs-json", str(prs),
                               "--scratch", str(scratch)]) == 2


def test_no_picks_log_is_stated_and_is_not_a_defect(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    code, out, _ = run_rail(tmp_path, scratch, capsys)
    assert code == 0
    assert f"Lane picks: no picks log in {scratch}" in out
    assert "not a defect" in out


def test_a_missing_scratch_directory_is_an_error(tmp_path, capsys):
    code, _, err = run_rail(tmp_path, tmp_path / "absent", capsys)
    assert code == 2
    assert "scratch directory not found" in err


def test_a_defect_without_check_prints_but_exits_zero(tmp_path, capsys):
    env = stage(tmp_path)
    scratch = pick(tmp_path, env, omp_usage(codex_used="20.0"))
    packet = tmp_path / "handoff-1.txt"
    packet.write_text(PACKET, encoding="utf-8")
    prs = tmp_path / "prs.json"
    prs.write_text("[]", encoding="utf-8")
    code = packet_writer.main(["--packet", str(packet), "--prs-json", str(prs),
                               "--scratch", str(scratch)])
    assert code == 0
    assert "DEFECT: pick AA1" in capsys.readouterr().out


def test_a_missing_pr_and_a_defect_both_report_and_exit_one(tmp_path, capsys):
    env = stage(tmp_path)
    scratch = pick(tmp_path, env, omp_usage(codex_used="20.0"))
    packet = tmp_path / "handoff-1.txt"
    packet.write_text(PACKET, encoding="utf-8")
    prs = tmp_path / "prs.json"
    prs.write_text(json.dumps([{"number": 9, "title": "held", "headRefName": "roll-held",
                                "url": "https://github.com/o/r/pull/9", "repo": "o/r"}]),
                   encoding="utf-8")
    code = packet_writer.main(["--packet", str(packet), "--prs-json", str(prs),
                               "--scratch", str(scratch), "--check"])
    out = capsys.readouterr().out
    assert code == 1
    assert "missing from § 3" in out and "DEFECT: pick AA1" in out


def test_callers_that_pass_no_scratch_see_the_old_output(tmp_path, capsys):
    packet = tmp_path / "handoff-1.txt"
    packet.write_text(PACKET, encoding="utf-8")
    prs = tmp_path / "prs.json"
    prs.write_text("[]", encoding="utf-8")
    assert packet_writer.main(["--packet", str(packet), "--prs-json", str(prs), "--check"]) == 0
    assert capsys.readouterr().out == "OK: all 0 open roll-* PR(s) present in § 3\n"


def note_launch(scratch, token="T-1", model="xai-oauth/grok-4.6"):
    """The line lane-launch.sh writes for a live launch before it asks for a record."""
    scratch.mkdir(exist_ok=True)
    with open(scratch / "lane-launches.tsv", "a", encoding="utf-8") as handle:
        handle.write(f"{token}\tAA1\tbuild\t1\t{model}\n")


LAUNCH_ARGS = ["--id", "AA1", "--round", "1", "--kind", "build", "--model", "xai-oauth/grok-4.6",
               "--source", "work-kind", "--work-kind", "mechanical_build", "--launch", "T-1"]


def inject_meters(monkeypatch, omp_text):
    """lane_pick.main with the two meter readers frozen, as build_record takes them."""
    meters = Meters(omp_text)
    real = lane_pick.build_record
    monkeypatch.setattr(lane_pick, "build_record", lambda **kw: real(
        env={}, now=NOW, anthropic_reader=meters.claude, omp_usage_reader=meters.omp, **kw))


def test_a_launch_with_its_record_passes_the_rail(tmp_path, capsys):
    scratch = pick(tmp_path, {}, omp_usage(codex_used="20.0"), launch="T-1")
    note_launch(scratch)
    code, out, err = run_rail(tmp_path, scratch, capsys)
    assert code == 0, (out, err)
    assert "none against pool guidance" in out


def test_a_failed_append_is_visible_to_the_rail_and_the_launch_is_unchanged(tmp_path, capsys, monkeypatch):
    scratch = tmp_path / "scratch"
    note_launch(scratch)
    inject_meters(monkeypatch, omp_usage(codex_used="20.0"))

    def refuse(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(lane_pick, "append_record", refuse)
    code = lane_pick.main(["--scratch", str(scratch), *LAUNCH_ARGS])
    printed = capsys.readouterr().out
    assert code == 0, "a record that cannot be written must not change the launch"
    assert printed.count("\n") == 1 and "pick record not written" in printed
    code, out, err = run_rail(tmp_path, scratch, capsys)
    assert code == 2, (out, err)
    assert "live launch AA1 build r1 (xai-oauth/grok-4.6) has no pick record" in err
    assert "launch T-1" in err
    assert "none against pool guidance" not in out


def test_a_stale_log_does_not_hide_a_launch_whose_record_is_missing(tmp_path, capsys):
    env = stage(tmp_path)
    scratch = pick(tmp_path, env, omp_usage(codex_used="100.0"), launch="T-0")
    note_launch(scratch, token="T-0")
    note_launch(scratch, token="T-1")
    code, out, err = run_rail(tmp_path, scratch, capsys)
    assert code == 2, (out, err)
    assert "launch T-1" in err and "launch T-0" not in err
