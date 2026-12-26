"""The lane pick line and the picks log, from the helper and from lane-launch.sh.

Meters are frozen: the helper tests inject the two readers the way
``meter_board`` does, and the launcher tests run against PATH shims for codex,
git and omp (``omp usage`` replays canned text). Nothing reads the keychain,
the network or a live ledger.
"""
from __future__ import annotations

import errno
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
ROOT = Path(__file__).resolve().parents[2]
TESTS = Path(__file__).resolve().parent
for sub in (TESTS, ROOT / "scripts", ROOT / "skills" / "_lib", ROOT / "scripts" / "lanes"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import anthropic_usage as au  # noqa: E402
import lane_pick  # noqa: E402
import lane_picks  # noqa: E402
import test_lane_launch_work_kind as wk  # noqa: E402
from ledger import guidance as guidance_lib  # noqa: E402
from ledger import open_ledger  # noqa: E402
from test_lane_engine_identity import (
    EngineRepo, ENGINE_FIXTURE, isolated_environment, real_engine, scratch_guard,
)

pytestmark = pytest.mark.usefixtures("real_engine")

NOW = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
GROK = "xai-oauth/grok-4.7"
SOL = "openai-codex/gpt-6.1-sol"


def omp_usage(codex_used="20.0", grok_used="20.0"):
    return (
        "Usage · fetched 2s ago\n"
        "Openai Codex — 1 account\n"
        f"  7 days  {codex_used}% used · resets in 3d\n"
        "Xai Oauth — 1 account\n"
        f"  7 days  {grok_used}% used · resets in 3d\n"
    )


def claude_reading():
    return au.UsageReading(status="ok", checked_at="2026-10-19T12:00:00Z", raw={
        "five_hour": {"utilization": 10.0, "resets_at": "2026-10-19T14:00:00Z"},
        "seven_day": {"utilization": 10.0, "resets_at": "2026-10-24T12:00:00Z"},
        "limits": [],
    })


class Readers:
    def __init__(self, omp_text=None, claude=None):
        self.omp_text = omp_text
        self.claude = claude
        self.claude_calls = 0
        self.omp_calls = 0

    def read_claude(self):
        self.claude_calls += 1
        if self.claude is None:
            raise RuntimeError("keychain unavailable")
        return self.claude

    def read_omp(self):
        self.omp_calls += 1
        return lane_pick.meter_board.OmpUsageSample(text=self.omp_text, checked_at=None)


def make_ledger(root: Path, *items) -> dict[str, str]:
    db = root / "state" / "ledger.db"
    db.parent.mkdir(exist_ok=True)
    lg = open_ledger(db)
    for pool, direction in items:
        guidance_lib.record_guidance(lg, harness="pytest", actor="tester", pool=pool,
                                     direction=direction, reason="reset friday",
                                     starts="2026-10-19", expires="2026-10-25")
    lg.close()
    return {"LEDGER_DB": str(db)}


def record_for(readers, *, model=GROK, source="work-kind", work_kind="mechanical_build",
               env=None, pool_config=None):
    return lane_pick.build_record(
        scratch_id="EN1", kind="build", round_="2", model=model, source=source,
        work_kind=work_kind, pool_config=pool_config, env={} if env is None else env,
        now=NOW, anthropic_reader=readers.read_claude, omp_usage_reader=readers.read_omp,
    )


class PickRecordTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="lane-pick-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_a_work_kind_pick_records_model_job_reading_and_guidance(self) -> None:
        readers = Readers(omp_usage())
        rec = record_for(readers, env=make_ledger(self.tmp))
        self.assertEqual(
            (rec["schema"], rec["id"], rec["kind"], rec["round"], rec["work_kind"], rec["model"],
             rec["source"], rec["pool"], rec["at"]),
            ("lane-pick/v1", "EN1", "build", "2", "mechanical_build", GROK, "work-kind",
             "xai-grok", "2026-10-19T12:00:00Z"))
        self.assertEqual(rec["readings"], {"xai-grok": {
            "status": "ok", "detail": None,
            "windows": [{"label": "7d", "status": "healthy", "remaining_percent": 80.0,
                         "detail": None}]}})
        self.assertEqual(rec["guidance"], {"status": "ok", "detail": None, "items": []})
        self.assertEqual(
            rec["line"],
            "LANE_PICK=model xai-oauth/grok-4.7 (resolved from work kind); "
            "job build, work kind mechanical_build, row EN1 round 2; "
            "pool xai-grok reading 7d 80.0% left (healthy); guidance none in force")

    def test_a_pinned_pick_with_no_work_kind_says_so(self) -> None:
        rec = record_for(Readers(omp_usage()), source="caller-pinned", work_kind=None)
        self.assertIsNone(rec["work_kind"])
        self.assertEqual(rec["source"], "caller-pinned")
        self.assertIn("(caller-pinned); job build, work kind none, row EN1 round 2;", rec["line"])
        self.assertIn("guidance UNAVAILABLE (no ledger path (set LEDGER_DB))", rec["line"])
        self.assertEqual(rec["guidance"]["status"], "UNAVAILABLE")

    def test_a_burn_in_force_is_named_with_its_pool_reading_and_qualified_models(self) -> None:
        env = make_ledger(self.tmp, ("openai-codex", "burn"))
        rec = record_for(Readers(omp_usage()), env=env)
        (item,) = rec["guidance"]["items"]
        self.assertEqual((item["item_id"], item["pool"], item["direction"], item["qualified_models"]),
                         ("guidance-openai-codex-burn", "openai-codex", "burn", [SOL]))
        self.assertIn(
            "guidance burn openai-codex 2026-10-19 to 2026-10-25 (reset friday) "
            "[openai-codex: 7d 80.0% left (healthy); qualified: openai-codex/gpt-6.1-sol]",
            rec["line"])
        self.assertEqual(sorted(rec["readings"]), ["openai-codex", "xai-grok"])

    def test_the_guidance_field_names_the_item_not_just_a_count(self) -> None:
        env = make_ledger(self.tmp, ("openai-codex", "burn"))
        rec = record_for(Readers(omp_usage()), env=env)
        self.assertNotIn("guidance none in force", rec["line"])
        self.assertIn("burn openai-codex", rec["line"].split("guidance ", 1)[1])

    def test_a_protect_item_is_named_without_a_qualified_list(self) -> None:
        env = make_ledger(self.tmp, ("openai-codex", "protect"))
        rec = record_for(Readers(omp_usage()), env=env)
        (item,) = rec["guidance"]["items"]
        self.assertIsNone(item["qualified_models"])
        self.assertIn("protect openai-codex 2026-10-19 to 2026-10-25 (reset friday)", rec["line"])
        self.assertEqual(sorted(rec["readings"]), ["xai-grok"], "only burned pools are sampled")

    def test_guidance_out_of_its_window_is_not_in_force(self) -> None:
        env = make_ledger(self.tmp, ("openai-codex", "burn"))
        late = lane_pick.build_record(
            scratch_id="EN1", kind="build", round_="1", model=GROK, source="work-kind",
            work_kind="mechanical_build", env=env, now=NOW + timedelta(days=30),
            anthropic_reader=Readers().read_claude, omp_usage_reader=Readers(omp_usage()).read_omp)
        self.assertEqual(late["guidance"]["items"], [])
        self.assertIn("guidance none in force", late["line"])

    def test_an_unavailable_meter_is_stated_and_never_blocks(self) -> None:
        rec = record_for(Readers(omp_text=None))
        self.assertEqual(rec["readings"]["xai-grok"]["status"], "UNAVAILABLE")
        self.assertIn("pool xai-grok reading UNAVAILABLE: window is absent from the secondary usage sample",
                      rec["line"])
        lane_picks.validate_record(rec, "record")

    def test_a_reader_that_raises_is_unavailable_not_fatal(self) -> None:
        class Boom(Readers):
            def read_omp(self):
                raise OSError("no omp")

        rec = record_for(Boom())
        self.assertEqual(rec["readings"]["xai-grok"]["status"], "UNAVAILABLE")

    def test_a_relative_ledger_path_is_unavailable_with_the_reason(self) -> None:
        rec = record_for(Readers(omp_usage()), env={"LEDGER_DB": "relative/ledger.db"})
        self.assertEqual(rec["guidance"]["status"], "UNAVAILABLE")
        self.assertIn("ledger path must be absolute", rec["guidance"]["detail"])

    def test_a_missing_ledger_file_is_unavailable(self) -> None:
        rec = record_for(Readers(omp_usage()), env={"LEDGER_DB": str(self.tmp / "absent.db")})
        self.assertEqual(rec["guidance"]["status"], "UNAVAILABLE")

    def test_the_claude_meter_is_sampled_only_when_the_claude_pool_is_involved(self) -> None:
        readers = Readers(omp_usage())
        record_for(readers)
        self.assertEqual(readers.claude_calls, 0)
        self.assertEqual(readers.omp_calls, 1)

    def test_a_claude_pick_reads_the_plan_meter_and_not_omp_usage(self) -> None:
        readers = Readers(omp_text=None, claude=claude_reading())
        rec = record_for(readers, model="claude-sonnet-5-5")
        self.assertEqual(rec["pool"], "claude")
        self.assertEqual(readers.omp_calls, 0)
        windows = {w["label"]: w["remaining_percent"] for w in rec["readings"]["claude"]["windows"]
                   if w["remaining_percent"] is not None}
        self.assertEqual(windows, {"5h": 90.0, "7d": 90.0})

    def test_an_unreadable_claude_meter_is_unavailable(self) -> None:
        rec = record_for(Readers(), model="claude-sonnet-5-5")
        self.assertEqual(rec["readings"]["claude"]["status"], "UNAVAILABLE")
        self.assertIn("keychain unavailable", rec["readings"]["claude"]["detail"])

    def test_a_model_outside_the_pool_configuration_has_no_pool(self) -> None:
        rec = record_for(Readers(omp_usage()), model="acme-oauth/unlisted-1")
        self.assertIsNone(rec["pool"])
        self.assertIn("pool unknown reading UNAVAILABLE: model is not in the pool configuration",
                      rec["line"])

    def test_a_pool_configuration_that_does_not_load_is_stated(self) -> None:
        bad = self.tmp / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        rec = record_for(Readers(omp_usage()), pool_config=str(bad))
        self.assertIsNone(rec["pool"])
        self.assertIn("pool configuration did not load", rec["line"])

    def test_append_writes_one_json_line_per_pick(self) -> None:
        scratch = self.tmp / "scratch"
        first = record_for(Readers(omp_usage()))
        second = record_for(Readers(omp_usage()), source="caller-pinned")
        lane_pick.append_record(scratch, first)
        path = lane_pick.append_record(scratch, second)
        self.assertEqual(path.name, "lane-picks.jsonl")
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["source"] for line in lines], ["work-kind", "caller-pinned"])
        self.assertEqual(len(lane_picks.read_picks(path)), 2)


def pick_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.startswith("LANE_PICK=")]


class LauncherPickHarness:
    """The launcher fixture shared with test_lane_pick_packet_rail.py."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="lane-pick-launch-")
        self.addCleanup(tmp.cleanup)
        self.lane = wk.LaneFixture(Path(tmp.name))
        self.lane.catalog.write_text(json.dumps({"models": [
            {"selector": GROK, "contextWindow": 262144},
            {"selector": SOL, "contextWindow": 1000000},
        ]}), encoding="utf-8")
        manifest = json.loads((ENGINE_FIXTURE / "adapter.json").read_text())
        # Replacing LaneFixture's engine must preserve its synthetic hook binding.
        manifest["entries"]["G"] = scratch_guard(self.lane.home)
        adapter = EngineRepo(
            self.lane.root / "adapter",
            source=(ENGINE_FIXTURE / "engine.py").read_text(),
            manifest=manifest,
            config_home=self.lane.home / ".config",
        )
        real_git = shutil.which("git")
        git_stub = self.lane.bin / "git"
        git_stub.write_text(
            '#!/bin/sh\n'
            f'if [ "$2" = "{adapter.path}" ]; then exec "{real_git}" "$@"; fi\n'
            + git_stub.read_text().split("\n", 1)[1]
        )
        self.set_usage(omp_usage())
        # The runner's own ledger setting must never reach the launcher.
        run = self.lane.run
        self.lane.run = lambda *a, extra_env=None, **kw: run(
            *a, extra_env={"LEDGER_DB": "", **(extra_env or {})}, **kw)

    def set_usage(self, text: str) -> None:
        usage = self.lane.root / "omp-usage.txt"
        usage.write_text(text, encoding="utf-8")
        self.lane._executable(
            "omp",
            '#!/bin/sh\nprintf "omp %s\\n" "$*" >>"$CALL_LOG"\n'
            f'[ "$1" = usage ] && {{ cat "{usage}"; exit 0; }}\nexit 97\n')

    def log(self) -> Path:
        return self.lane.scratch / "lane-picks.jsonl"

    def records(self) -> list[dict]:
        return [json.loads(line) for line in self.log().read_text(encoding="utf-8").splitlines()]

    def live(self, *args: str, model: str | None = None, env: dict[str, str] | None = None,
             script: Path = wk.LANE):
        worktree, real_git = wk.linked_worktree(self)
        positionals = [str(worktree), "high", str(self.lane.brief),
                       str(self.lane.root / f"live-{self.lane.runs}.json")]
        if model is not None:
            positionals.insert(1, model)
        return self.lane.run(*args, dry_run=False, positionals=positionals, script=script,
                             extra_env={"TEST_REAL_GIT": real_git, **(env or {})})

    def launch_notes(self) -> list[list[str]]:
        path = self.lane.scratch / "lane-launches.tsv"
        return [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]

    def assert_refused_without_a_launch_note(self, result, diagnostic: str) -> None:
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(diagnostic, result.stderr.splitlines())
        self.assertEqual(pick_lines(result), [], "a refused launch prints no pick line")
        self.assertFalse((self.lane.scratch / "lane-launches.tsv").exists(),
                         "a refused launch must leave no launch note")
        self.assertFalse(self.log().exists(), "a refused launch must leave no pick log")
        # A refusal before the probe may leave no calls log at all.
        calls = (self.lane.calls.read_text(encoding="utf-8").splitlines()
                 if self.lane.calls.exists() else [])
        self.assertEqual([c for c in calls if "omp -p" in c or "omp usage" in c], [],
                         "no lane process and no meter read may start for a refused launch")
        self.assertFalse((self.lane.scratch / "handback").is_dir(),
                         "a refused launch leaves no hand-back directory")

    def assert_directory_refused_at_preflight(self, suffix: str) -> None:
        requested = self.lane.root / f"live-{self.lane.runs}.json"
        blocker = requested.with_suffix(suffix)
        blocker.mkdir()
        original = blocker.lstat()
        result = self.live("--work-kind", "mechanical_build")
        self.assert_refused_without_a_launch_note(
            result, f"lane_capture_failed: {requested}: unsafe or changed capture: {blocker.name}")
        self.assertTrue(os.path.samestat(original, blocker.lstat()), "preflight replaced the blocker")
        self.assertEqual(list(blocker.iterdir()), [])
        self.assertFalse(requested.with_suffix(".capture").exists(), "preflight reserved the result")

    def assert_a_retry_notes_one_launch_with_its_record(self) -> None:
        result = self.live("--work-kind", "mechanical_build")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (note,) = self.launch_notes()
        (rec,) = self.records()
        self.assertEqual(note, [rec["launch"], rec["id"], "review", "1", GROK])
        self.assertEqual(pick_lines(result), [rec["line"]])


class LauncherPickTests(LauncherPickHarness, unittest.TestCase):
    def test_a_dry_run_work_kind_launch_prints_exactly_one_pick_line(self) -> None:
        result = self.lane.run("--work-kind", "mechanical_build")
        self.assertEqual(result.returncode, 0, result.stderr)
        (line,) = pick_lines(result)
        self.assertEqual(
            line,
            "LANE_PICK=model xai-oauth/grok-4.7 (resolved from work kind); "
            "job review, work kind mechanical_build, row WK1 round 1; "
            "pool xai-grok reading 7d 80.0% left (healthy); "
            "guidance UNAVAILABLE (no ledger path (set LEDGER_DB))")

    def test_a_dry_run_writes_no_picks_log(self) -> None:
        self.lane.run("--work-kind", "mechanical_build")
        self.assertFalse(self.log().exists(), "a dry run launches nothing, so it records no pick")

    def test_a_pinned_launch_prints_one_caller_pinned_line(self) -> None:
        result = self.lane.run(positionals=[str(ROOT), GROK, "high", str(self.lane.brief),
                                            str(self.lane.root / "pinned.json")])
        self.assertEqual(result.returncode, 0, result.stderr)
        (line,) = pick_lines(result)
        self.assertIn("model xai-oauth/grok-4.7 (caller-pinned); job review, work kind none,", line)
        self.assertIn("pool xai-grok reading 7d 80.0% left (healthy);", line)

    def test_a_pinned_model_with_a_work_kind_is_caller_pinned_with_the_kind(self) -> None:
        result = self.lane.run("--work-kind", "review", positionals=[
            str(ROOT), GROK, "high", str(self.lane.brief), str(self.lane.root / "p.json")])
        (line,) = pick_lines(result)
        self.assertIn("(caller-pinned); job review, work kind review,", line)

    def test_the_pick_line_does_not_change_the_pick(self) -> None:
        result = self.lane.run("--work-kind", "mechanical_build")
        self.assertEqual(wk.receipt(result, "LANE_MODEL"), GROK)
        self.assertEqual(wk.planned_model(result), GROK)

    def test_a_live_launch_prints_the_line_and_appends_the_same_record(self) -> None:
        result = self.live("--work-kind", "mechanical_build")
        self.assertEqual(result.returncode, 0, result.stderr)
        (line,) = pick_lines(result)
        (rec,) = self.records()
        self.assertEqual(rec["line"], line)
        self.assertEqual((rec["id"], rec["kind"], rec["round"], rec["work_kind"], rec["model"],
                          rec["source"], rec["pool"]),
                         ("WK1", "review", "1", "mechanical_build", GROK, "work-kind", "xai-grok"))
        lane_picks.validate_record(rec, "record")

    def test_a_live_launch_notes_itself_and_its_record_carries_the_launch_token(self) -> None:
        self.live("--work-kind", "mechanical_build")
        (rec,) = self.records()
        (note,) = self.launch_notes()
        self.assertEqual(note, [rec["launch"], "WK1", "review", "1", GROK])

    def test_a_dry_run_notes_no_launch(self) -> None:
        self.lane.run("--work-kind", "mechanical_build")
        self.assertFalse((self.lane.scratch / "lane-launches.tsv").exists())

    def test_a_launch_whose_helper_cannot_run_is_visible_to_the_rail(self) -> None:
        normal = self.live("--work-kind", "mechanical_build")
        # A tree with the launcher and its scripts but not the modules the helper
        # imports: the helper fails, the launcher prints its fallback line, and the
        # launch itself goes on.
        tree = self.lane.root / "tree"
        shutil.copytree(ROOT / "scripts", tree / "scripts",
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
        for relative in wk.TREE_SKILL_FILES:
            (tree / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, tree / relative)
        result = self.live(model=GROK, script=tree / "scripts" / "lane-launch.sh")
        self.assertEqual(result.returncode, normal.returncode, result.stderr)
        (line,) = pick_lines(result)
        self.assertIn("pick helper did not run); pick record not written", line)
        self.assertEqual(len(self.records()), 1, "the fallback launch wrote no record")
        self.assertEqual(len(self.launch_notes()), 2)

    def test_a_launch_whose_receipt_cannot_be_written_is_refused_before_it_starts(self) -> None:
        # Both scratch files refuse an append (a directory stands in for an
        # unwritable file, whoever runs the test). The launch must not start.
        (self.lane.scratch / "lane-launches.tsv").mkdir()
        (self.lane.scratch / "lane-picks.jsonl").mkdir()
        result = self.live("--work-kind", "mechanical_build")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("lane_launch_receipt_unwritable", result.stderr)
        self.assertEqual(pick_lines(result), [], "a refused launch prints no pick line")
        calls = self.lane.calls.read_text(encoding="utf-8").splitlines()
        self.assertEqual([c for c in calls if "omp -p" in c or "omp usage" in c], [],
                         "no lane process and no meter read may start for a refused launch")
        # The hand-back directory is created before the note; nothing is put in it.
        self.assertEqual(list((self.lane.scratch / "handback" / "WK1-r1").iterdir()), [],
                         "nothing else is written for a refused launch")
        self.assertFalse((self.lane.scratch / "spawns.tsv").exists())

    def test_a_launch_into_a_scratch_that_does_not_exist_yet_notes_itself(self) -> None:
        self.lane.scratch.rmdir()
        result = self.live("--work-kind", "mechanical_build")
        self.assertEqual(result.returncode, 0, result.stderr)
        (note,) = self.launch_notes()
        self.assertEqual(note[1:], ["WK1", "review", "1", GROK])

    def test_config_directory_refused_at_preflight_leaves_no_launch_note(self) -> None:
        self.assert_directory_refused_at_preflight(".omp-config.yml")
        self.assert_a_retry_notes_one_launch_with_its_record()

    def test_config_collision_after_reservation_refuses_the_write_without_a_launch(self) -> None:
        # Compete only during the real sandbox probe, after preflight and reservation.
        codex = self.lane.bin / "codex"
        probe = codex.read_text(encoding="utf-8")
        self.lane._executable("codex", probe.replace(
            "*lane-probe*)", """*lane-probe*)
                if [ -f "${CALL_LOG%/*}/live-0.capture" ]; then
                    (set -C; echo competing > "${CALL_LOG%/*}/live-0.omp-config.yml")
                fi
                """))
        result = self.live("--work-kind", "mechanical_build")
        self.assert_refused_without_a_launch_note(result, "lane_launch_background_config_unwritable")
        root = self.lane.root
        config = root / "live-0.omp-config.yml"
        collision = FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), config.name)
        self.assertIn(f"lane_capture_failed: {config}: {collision}", result.stderr.splitlines())
        self.assertEqual(config.read_bytes(), b"competing\n")
        marker = (root / "live-0.capture").lstat()
        self.assertTrue(stat.S_ISREG(marker.st_mode))
        self.assertEqual(marker.st_nlink, 1)
        self.assertFalse((root / "live-0.json").exists())
        self.assertFalse((root / "live-0.events.jsonl").exists())
        self.assertEqual((root / "WK1-review-r1.done").read_bytes(), b"2\n")

    def test_a_launch_refused_at_the_lane_root_registration_leaves_no_launch_note(self) -> None:
        # A directory stands in for the lane-roots registry, so the real register
        # helper cannot read it and fails.
        blocker = self.lane.scratch / "lane-roots.tsv"
        blocker.mkdir()
        result = self.live("--work-kind", "mechanical_build")
        self.assert_refused_without_a_launch_note(result, "lane_launch_lane_root_unregistered")
        blocker.rmdir()
        self.assert_a_retry_notes_one_launch_with_its_record()

    def test_a_launch_whose_handback_directory_cannot_be_created_leaves_no_launch_note(
            self) -> None:
        # A file stands where the hand-back directory's parent must go, so the
        # directory cannot be created.
        blocker = self.lane.scratch / "handback"
        blocker.write_text("not a directory\n", encoding="utf-8")
        result = self.live("--work-kind", "mechanical_build")
        self.assert_refused_without_a_launch_note(result, "lane_launch_handback_dir_uncreatable")
        blocker.unlink()
        self.assert_a_retry_notes_one_launch_with_its_record()

    def test_result_directory_refused_at_preflight_leaves_no_launch_note(self) -> None:
        self.assert_directory_refused_at_preflight(".json")
        self.assert_a_retry_notes_one_launch_with_its_record()

    def test_a_failed_pick_append_with_a_written_receipt_does_not_stop_the_launch(self) -> None:
        (self.lane.scratch / "lane-picks.jsonl").mkdir()
        result = self.live("--work-kind", "mechanical_build")
        self.assertEqual(result.returncode, 0, result.stderr)
        (line,) = pick_lines(result)
        self.assertIn("pick record not written", line)
        self.assertEqual(len(self.launch_notes()), 1)

    def test_two_launches_append_two_records(self) -> None:
        self.live("--work-kind", "mechanical_build")
        self.live("--work-kind", "mechanical_build")
        self.assertEqual([r["id"] for r in self.records()], ["WK1", "WK2"])

    def test_a_refused_launch_prints_no_pick_line_and_records_nothing(self) -> None:
        result = self.lane.run("--work-kind", "deployment")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(pick_lines(result), [])
        self.assertFalse(self.log().exists())

    def test_a_launch_still_proceeds_when_the_pick_helper_cannot_run(self) -> None:
        script = wk.isolated_launcher(self.lane.root, resolver_output=f"{GROK}\tpool-config stub\n")
        result = self.lane.run("--work-kind", "mechanical_build", script=script)
        self.assertEqual(result.returncode, 0, result.stderr)
        (line,) = pick_lines(result)
        self.assertIn("model xai-oauth/grok-4.7 (work-kind); job review, work kind mechanical_build,", line)
        self.assertIn("guidance UNAVAILABLE (pick helper did not run); pick record not written", line)
        self.assertEqual(wk.planned_model(result), GROK)

    def test_an_unreadable_meter_prints_unavailable_and_launches(self) -> None:
        self.lane._executable("omp", '#!/bin/sh\nexit 97\n')
        result = self.live("--work-kind", "mechanical_build")
        self.assertEqual(result.returncode, 0, result.stderr)
        (line,) = pick_lines(result)
        self.assertIn("pool xai-grok reading UNAVAILABLE:", line)


if __name__ == "__main__":
    unittest.main()
