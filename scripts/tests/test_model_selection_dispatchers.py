#!/usr/bin/env python3
"""Exercise the Gemini Pro dispatch refusal at the two roll dispatchers.

Gemini Pro is never dispatched (owner decision 2026-09-27). The guard and the
lane launcher are covered in test_model_selection.py; this file owns the
roll-queue.sh and roll-post-fix.sh boundaries, which are not lanes code. Each
case runs the real script against PATH shims that record any external call, and
the refusal must come before any of them.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "tests"))
from test_lane_engine_identity import (  # noqa: E402
    declare_scratch_engine, install_pool_baseline, only_git_read_forms, write_git_read_shim,
)

PRO = "google-antigravity/gemini-3.1-pro"


class DispatcherRefusalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="model-selection-dispatchers-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.marker = self.root / "external-calls"
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for name in ("codex", "omp", "gh"):
            shim = bin_dir / name
            shim.write_text('#!/bin/sh\nprintf "%s\\n" "$0" >> "$CALL_MARKER"\nexit 91\n')
            shim.chmod(0o755)
        # git forwards only the engine's three read forms; anything else exits 91.
        write_git_read_shim(bin_dir / "git", shutil.which("git"))
        home = self.root / "home"
        home.mkdir()
        config_home = home / ".config"
        declare_scratch_engine(self.root / "engine", config_home, guard_home=home)
        install_pool_baseline(config_home)
        self.env = dict(os.environ, HOME=str(home), CALL_MARKER=str(self.marker),
                        XDG_CONFIG_HOME=str(config_home),
                        PATH=f"{bin_dir}:{os.environ['PATH']}", ROLL_MODEL=PRO)
        self.env.pop("OMP_MODEL_SELECTION_REASON", None)
        job = self.root / "scratch" / "R"
        job.mkdir(parents=True)
        (job / "worktree").symlink_to(ROOT, target_is_directory=True)
        (job / "brief-1.md").write_text("Review the isolated fixture.")
        (job / "pr-number.txt").write_text("1\n")
        (job / "findings-r1.md").write_text("One isolated prior finding.\n")
        self.env["ROLL_HOOK"] = str(home / ".claude/hooks/destructive-command-guard.omp-hook.mjs")

    def assert_only_git_read_forms(self):
        text = self.marker.read_text() if self.marker.exists() else ""
        self.assertTrue(only_git_read_forms(text), text)

    def dispatchers(self):
        scratch = str(self.root / "scratch")
        return (
            ("roll-queue.sh", ["--scratch", scratch, "R", "1"]),
            ("roll-post-fix.sh", ["--scratch", scratch, "--repo", "example/repo", "R", "1"]),
        )

    def test_pro_refuses_before_any_external_call(self):
        for script, args in self.dispatchers():
            with self.subTest(script=script):
                if self.marker.exists():
                    self.marker.unlink()
                result = subprocess.run(["bash", str(ROOT / "scripts" / script), *args],
                                        env=self.env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn("gemini_pro_refused", result.stderr)
                self.assert_only_git_read_forms()  # refusal precedes model discovery, push and launch

    def test_pro_refuses_regardless_of_any_reason_offered(self):
        # A caller cannot talk their way past the guard at the real dispatcher
        # boundary, not just the bare guard function.
        for reason in (
            None,
            "Flash could not resolve the specific concurrency finding",
            "adversarial review requires it",
        ):
            with self.subTest(reason=reason):
                if self.marker.exists():
                    self.marker.unlink()
                env = dict(self.env)
                if reason is not None:
                    env["OMP_MODEL_SELECTION_REASON"] = reason
                result = subprocess.run(
                    ["bash", str(ROOT / "scripts/roll-queue.sh"), "--scratch",
                     str(self.root / "scratch"), "R", "1"],
                    env=env, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn("gemini_pro_refused", result.stderr)
                self.assert_only_git_read_forms()


if __name__ == "__main__":
    unittest.main()
