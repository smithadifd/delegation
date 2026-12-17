"""lane_pick never names a retired pool's saved guidance or samples that pool."""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for sub in (ROOT / "scripts", ROOT / "skills" / "_lib", ROOT / "scripts" / "lanes"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import lane_pick  # noqa: E402
from ledger import guidance as guidance_lib  # noqa: E402
from ledger import open_ledger  # noqa: E402

import pytest  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts" / "tests"))
from test_lane_engine_identity import isolated_environment, real_engine  # noqa: E402,F401

# The retired-pool rule is read through the declared engine, so the load needs one.
pytestmark = pytest.mark.usefixtures("real_engine")

NOW = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
RETIRED = "opencode-go"
KEPT = "openai-codex"


def no_reader():
    raise RuntimeError("no live reader")


class RetiredPoolGuidanceTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="lane-pick-retired-")
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "ledger.db"
        self.db, self.tmp = db, Path(tmp.name)
        lg = open_ledger(db)
        for pool, direction in ((RETIRED, "burn"), (RETIRED, "protect"), (KEPT, "burn")):
            guidance_lib.record_guidance(
                lg, harness="pytest", actor="tester", pool=pool, direction=direction,
                reason="reset friday", starts="2026-10-19", expires="2026-10-30")
        lg.close()
        self.record = lane_pick.build_record(
            scratch_id="P1", kind="review", round_="1", model="claude-opus-5-5",
            source="caller-pinned", work_kind=None, env={"LEDGER_DB": str(db)}, now=NOW,
            anthropic_reader=no_reader, omp_usage_reader=no_reader)

    def test_an_unreadable_retired_rule_leaves_guidance_unavailable_with_no_items(self) -> None:
        # C65: never unfiltered guidance when the retired rule cannot be read.
        from unittest import mock

        broken = self.tmp / "broken-guard.sh"
        broken.write_text("model_selection_check() { return 0; }\n")
        with mock.patch.object(lane_pick.meter_board, "MODEL_SELECTION_PATH", broken):
            status, detail, items = lane_pick.read_guidance({"LEDGER_DB": str(self.db)}, NOW.date())
        self.assertEqual(status, lane_pick.lane_picks.UNAVAILABLE, detail)
        self.assertEqual(items, [])

    def test_the_pick_takes_its_windows_from_the_loaded_configuration(self) -> None:
        # C72: the readings use the windows of the configuration the pick loaded.
        from unittest import mock

        seen = []

        def record(pools, anthropic_reader, omp_usage_reader, windows=()):
            seen.append(windows)
            return {pool: {"status": lane_pick.lane_picks.UNAVAILABLE, "detail": "stub", "windows": []}
                    for pool in pools}

        with mock.patch.object(lane_pick, "sample_readings", record):
            lane_pick.build_record(
                scratch_id="P1", kind="review", round_="1", model="xai-oauth/grok-4.7",
                source="caller-pinned", work_kind=None, env={}, now=NOW,
                anthropic_reader=no_reader, omp_usage_reader=no_reader)
        config, error = lane_pick.load_config(None)
        self.assertIsNone(error)
        self.assertEqual(seen, [lane_pick.meter_board.declared_windows(config)])
        self.assertTrue(seen[0], "the example baseline declares windows")

    def test_the_line_names_no_retired_pool(self) -> None:
        self.assertNotIn(RETIRED, self.record["line"])

    def test_the_record_guidance_lists_no_retired_pool_item(self) -> None:
        pools = [i["pool"] for i in self.record["guidance"]["items"]]
        self.assertNotIn(RETIRED, pools)
        self.assertEqual(pools, [KEPT])

    def test_a_retired_pool_is_not_sampled(self) -> None:
        self.assertNotIn(RETIRED, self.record["readings"])
        self.assertIn(KEPT, self.record["readings"])

    def test_the_non_retired_guidance_is_still_in_the_line(self) -> None:
        self.assertIn(f"guidance burn {KEPT} 2026-10-19 to 2026-10-30", self.record["line"])


if __name__ == "__main__":
    unittest.main()
