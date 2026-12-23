#!/usr/bin/env python3
"""mix_report.py reads the spawn rows a real lane-launch.sh run writes.

The launcher tests (test-lane-launch.sh, test_lane_launch_work_kind.py) own what
the launcher writes. This file owns the other half: the session-handoff mix
report attributing those rows, because that report is not lanes code. Each case
runs the real launcher against PATH shims for git, codex and omp, then runs the
real report on the scratch folder the launcher wrote.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = Path(__file__).resolve().parent
MIX_REPORT = ROOT / "skills" / "session-handoff" / "mix_report.py"
for sub in (TESTS, ROOT / "skills" / "session-handoff"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import mix_report as mr  # noqa: E402
import test_lane_launch_work_kind as wk  # noqa: E402

MODEL = "xai-oauth/grok-4.6"


class MixReportAttributionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="lane-launch-mix-report-")
        self.addCleanup(tmp.cleanup)
        self.lane = wk.LaneFixture(Path(tmp.name))
        self.worktree, self.real_git = wk.linked_worktree(self)
        # A checker inside the lane's writable roots is refused as unconfined.
        self.checker = wk.checkout_fixture(self, "mix-report-checker-") / "checker.py"
        self.checker.write_text("pass\n", encoding="utf-8")

    def launch(self, kind: str) -> subprocess.CompletedProcess[str]:
        """One live launch of the given kind into this fixture's scratch."""
        out = self.lane.root / f"{kind}.out"
        argv = ["bash", str(wk.LANE), "--scratch", str(self.lane.scratch), "--kind", kind]
        if kind == "build":
            base = subprocess.check_output(
                [self.real_git, "-C", str(self.worktree), "rev-parse", "HEAD"], text=True).strip()
            argv += ["--return-check", str(self.checker), "--base", base]
        argv += ["--id", f"MIX-{kind}", "--round", "1", str(self.worktree), MODEL, "high",
                 str(self.lane.brief), str(out)]
        env = dict(os.environ, HOME=str(self.lane.home), CALL_LOG=str(self.lane.calls),
                   XDG_CONFIG_HOME=str(self.lane.home / ".config"),
                   PATH=f"{self.lane.bin}{os.pathsep}{os.environ['PATH']}",
                   TEST_COMMON=str(self.lane.common), TEST_REAL_GIT=self.real_git,
                   LANE_LAUNCH_MODELS_JSON=str(self.lane.catalog),
                   TEST_RETURN=str(wk.FIXTURES / "lane-result-completed.jsonl"),
                   ROLL_HOOK=str(self.lane.hook), LEDGER_DB="")
        env.pop("OMP_MODEL_SELECTION_REASON", None)
        env.pop("CLAUDE_SESSION_ID", None)
        env.pop("CLAUDE_CODE_SESSION_ID", None)
        result = subprocess.run(argv, env=env, text=True, capture_output=True,
                                timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def mix_report(self) -> str:
        mix = subprocess.run(
            ["python3", str(MIX_REPORT), "--scratch", str(self.lane.scratch)],
            text=True, capture_output=True, check=False, timeout=60)
        self.assertEqual(mix.returncode, 0, mix.stdout + mix.stderr)
        return mix.stdout

    def test_a_build_lane_row_is_attributed_to_the_builder(self) -> None:
        self.launch("build")
        out = self.mix_report()
        self.assertIn("unattributed: 0", out, "mix_report must classify the 8-field row")
        self.assertIn(MODEL, out, "mix_report must name the stub-run model")
        report = mr.build_report(self.lane.scratch)
        self.assertEqual(report.unattributed, ())
        self.assertEqual(report.matrix[MODEL]["builder"], 1)
        self.assertEqual(report.matrix[MODEL].get("reviewer-empirical", 0), 0)

    def test_a_review_lane_row_is_reviewer_empirical(self) -> None:
        self.launch("review")
        out = self.mix_report()
        self.assertIn("unattributed: 0", out)
        self.assertIn("mandatory (reviewer-empirical) = 1", out)
        self.assertIn("discretionary (reviewer-blind) = 0", out)

    def test_a_blind_lane_row_is_reviewer_blind(self) -> None:
        self.launch("blind")
        out = self.mix_report()
        self.assertIn("unattributed: 0", out)
        self.assertIn("mandatory (reviewer-empirical) = 0", out)
        self.assertIn("discretionary (reviewer-blind) = 1", out)

    def test_a_capacity_retry_row_is_attributed(self) -> None:
        # The retry path writes a different row (retry=1); it must still classify.
        case = wk.CapacityRetryTests("run_case")
        case.setUp()
        self.addCleanup(case.doCleanups)
        result, count, _delays = case.run_case(1)
        self.assertEqual(count, 2, "one capacity failure must cause one retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        mix = subprocess.run(
            ["python3", str(MIX_REPORT), "--scratch", str(case.fixture.scratch)],
            text=True, capture_output=True, check=False, timeout=60)
        self.assertEqual(mix.returncode, 0, mix.stdout + mix.stderr)
        self.assertIn("unattributed: 0", mix.stdout)


if __name__ == "__main__":
    unittest.main()
