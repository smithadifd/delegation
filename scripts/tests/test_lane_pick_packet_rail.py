"""The packet check reads the picks log and launch notes lane-launch.sh writes.

test_lane_pick.py owns what the launcher writes. This file owns the other half:
the packet writer's rail (``packet_writer.py --check``) judging those records,
because the packet writer is not lanes code. Each case runs the real launcher
against PATH shims (the same fixture test_lane_pick.py uses), then runs the real
rail on the scratch folder the launcher wrote.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = Path(__file__).resolve().parent
for sub in (TESTS, ROOT / "scripts", ROOT / "skills" / "_lib"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import test_lane_launch_work_kind as wk  # noqa: E402
from ledger import guidance as guidance_lib  # noqa: E402
from ledger import open_ledger  # noqa: E402
from test_lane_pick import (  # noqa: E402
    GROK, SOL, LauncherPickHarness, omp_usage, pick_lines,
)

PACKET_WRITER = ROOT / "skills" / "orchestrate" / "packet_writer.py"


class PacketRailTests(LauncherPickHarness, unittest.TestCase):
    def packet_rail(self) -> subprocess.CompletedProcess[str]:
        packet = self.lane.root / "handoff.txt"
        packet.write_text("# handoff\n## § 0 Rules\nSTART: WK1\n\n## § 3 Lanes\n", encoding="utf-8")
        prs = self.lane.root / "prs.json"
        prs.write_text("[]", encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(PACKET_WRITER), "--packet", str(packet), "--prs-json", str(prs),
             "--scratch", str(self.lane.scratch), "--check"],
            capture_output=True, text=True, check=False, timeout=60)

    def assert_rail_clean(self) -> None:
        rail = self.packet_rail()
        self.assertEqual(rail.returncode, 0, rail.stdout + rail.stderr)

    def test_a_live_launch_that_notes_itself_passes_the_rail(self) -> None:
        self.live("--work-kind", "mechanical_build")
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(len(self.launch_notes()), 1)
        self.assert_rail_clean()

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
        rail = self.packet_rail()
        self.assertEqual(rail.returncode, 2, rail.stdout + rail.stderr)
        self.assertIn("live launch WK2 review r1 (xai-oauth/grok-4.7) has no pick record", rail.stderr)
        self.assertNotIn("WK1 review", rail.stderr)

    def refuse_then_retry(self, blocker: Path, remove, token: str, *,
                          mkdir: bool = True) -> None:
        """A refused launch leaves nothing for the rail; the retry then launches once."""
        if mkdir:
            blocker.mkdir()
        else:
            blocker.write_text("not a directory\n", encoding="utf-8")
        result = self.live("--work-kind", "mechanical_build")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(token, result.stderr)
        self.assertFalse((self.lane.scratch / "lane-launches.tsv").exists(),
                         f"a launch refused with {token} never started, so it must leave "
                         "no launch note")
        self.assert_rail_clean()
        remove(blocker)
        result = self.live("--work-kind", "mechanical_build")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (note,) = self.launch_notes()
        (rec,) = self.records()
        self.assertEqual(note, [rec["launch"], rec["id"], "review", "1", GROK])
        self.assert_rail_clean()

    def test_a_launch_refused_at_the_background_config_write_passes_the_rail(self) -> None:
        blocker = self.lane.root / f"live-{self.lane.runs}.omp-config.yml"
        self.refuse_then_retry(blocker, Path.rmdir, "lane_launch_background_config_unwritable")

    def test_a_launch_refused_at_the_lane_root_registration_passes_the_rail(self) -> None:
        blocker = self.lane.scratch / "lane-roots.tsv"
        self.refuse_then_retry(blocker, Path.rmdir, "lane_launch_lane_root_unregistered")

    def test_a_launch_whose_handback_directory_cannot_be_created_passes_the_rail(self) -> None:
        blocker = self.lane.scratch / "handback"
        self.refuse_then_retry(blocker, Path.unlink, "lane_launch_handback_dir_uncreatable",
                               mkdir=False)

    def test_a_launch_whose_old_output_cannot_be_removed_passes_the_rail(self) -> None:
        blocker = self.lane.root / f"live-{self.lane.runs}.json"
        self.refuse_then_retry(blocker, Path.rmdir, "lane_launch_output_unremovable")

    # The outcome: a burn on a pool with quota and a qualified model, a pick on
    # another pool, and the packet rail flags it.
    def stage_burn(self, direction="burn", pool="openai-codex") -> dict[str, str]:
        today = datetime.now(timezone.utc).date()
        db = self.lane.root / "state" / "ledger.db"
        db.parent.mkdir(exist_ok=True)
        lg = open_ledger(db)
        guidance_lib.record_guidance(
            lg, harness="pytest", actor="tester", pool=pool, direction=direction,
            reason="reset friday", starts=today - timedelta(days=1), expires=today + timedelta(days=5))
        lg.close()
        return {"LEDGER_DB": str(db)}

    def test_the_packet_rail_flags_a_launch_made_against_a_burn(self) -> None:
        env = self.stage_burn()
        result = self.live("--work-kind", "mechanical_build", env=env)
        (line,) = pick_lines(result)
        self.assertIn("guidance burn openai-codex", line)
        self.assertIn("qualified: openai-codex/gpt-6.1-sol", line)
        rail = self.packet_rail()
        self.assertEqual(rail.returncode, 1, rail.stdout + rail.stderr)
        self.assertIn("DEFECT: pick WK1 review r1", rail.stdout)
        self.assertIn("against guidance guidance-openai-codex-burn", rail.stdout)

    def test_the_packet_rail_passes_a_launch_on_the_burned_pool(self) -> None:
        env = self.stage_burn()
        self.live("--work-kind", "mechanical_build", model=SOL, env=env)
        self.assert_rail_clean()

    def test_the_packet_rail_passes_the_same_launch_under_a_protect_note(self) -> None:
        env = self.stage_burn(direction="protect")
        self.live("--work-kind", "mechanical_build", env=env)
        self.assert_rail_clean()

    def test_the_packet_rail_passes_when_the_burned_pool_is_out_of_quota(self) -> None:
        env = self.stage_burn()
        self.set_usage(omp_usage(codex_used="100.0"))
        self.live("--work-kind", "mechanical_build", env=env)
        self.assert_rail_clean()

    def test_the_packet_rail_passes_when_the_burned_pool_has_no_qualified_model(self) -> None:
        env = self.stage_burn(pool="xai-grok")
        self.live("--work-kind", "docs", model=SOL, env=env)
        self.assert_rail_clean()


if __name__ == "__main__":
    unittest.main()
