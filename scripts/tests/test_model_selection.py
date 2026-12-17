#!/usr/bin/env python3
"""Exercise the Gemini Pro dispatch refusal at the lane launcher and the guard.

The two roll dispatchers (roll-queue.sh, roll-post-fix.sh) are not lanes code;
their refusal cases are in test_model_selection_dispatchers.py.

Gemini Pro is never dispatched (owner decision 2026-09-27). There is no
reason, override, or receipt that changes that; Flash
(google-antigravity/gemini-3.8-flash) is the only supported Gemini lane.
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
FLASH = "google-antigravity/gemini-3.8-flash"


class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="model-selection-")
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

    def launches(self, model=PRO):
        scratch = str(self.root / "scratch")
        return (
            ("lane-launch.sh", ["--scratch", scratch, "--kind", "review", "--id", "R", "--round", "1",
                                str(ROOT), model, "high", "brief", str(self.root / "result.json")]),
        )

    def test_pro_refuses_before_any_external_call(self):
        for script, args in self.launches():
            with self.subTest(script=script):
                if self.marker.exists():
                    self.marker.unlink()
                result = subprocess.run(["bash", str(ROOT / "scripts" / script), *args],
                                        env=self.env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn("gemini_pro_refused", result.stderr)
                self.assert_only_git_read_forms()  # refusal precedes model discovery, push and launch

    def undeclare(self):
        (Path(self.env["XDG_CONFIG_HOME"]) / "harness-core" / "second-family-engine.json").unlink()

    def test_flash_without_a_declaration_refuses_unconfigured_before_any_external_call(self):
        # C36: with no declaration a non-Claude id refuses by name; the launcher makes no
        # git, model-discovery or launch call, and writes no result file.
        self.undeclare()
        for script, args in self.launches(FLASH):
            with self.subTest(script=script):
                result = subprocess.run(["bash", str(ROOT / "scripts" / script), *args],
                                        env=self.env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("lane_engine_unconfigured", result.stderr)
                self.assertFalse(self.marker.exists(), "the refusal precedes every external call")
                self.assertFalse((self.root / "result.json").exists())

    def test_gemini_pro_never_reaches_a_launch_declared_or_not(self):
        # C73: undeclared, Pro refuses lane_engine_unconfigured with no external call; declared,
        # it refuses gemini_pro_refused with only the engine's three git read forms.
        self.undeclare()
        result = self.guard(PRO)
        self.assertEqual(result.returncode, 2)
        self.assertIn("lane_engine_unconfigured", result.stderr)
        self.assertFalse(self.marker.exists())

    def guard(self, model, env_extra=None):
        env = dict(self.env, **(env_extra or {}))
        args = ["bash", "-c", 'source "$1"; model_selection_check "$2"', "guard",
                str(ROOT / "scripts/model-selection.sh"), model]
        return subprocess.run(args, env=env, capture_output=True, text=True)

    def test_flash_dispatches_without_refusal(self):
        result = self.guard(FLASH)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_retired_opencode_go_selector_is_refused_by_name(self):
        for selector in (
            "opencode-go/glm-5.3-flash",
            "opencode-go/grok-4.7",
            "  OpenCode-Go/Claude-Sonnet-5-5 ",
        ):
            with self.subTest(selector=selector):
                result = self.guard(selector)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("pool_config_retired_pool", result.stderr)
                route = subprocess.run(
                    ["bash", "-c", 'source "$1"; native_provider_route_check "$2"', "guard",
                     str(ROOT / "scripts/model-selection.sh"), selector],
                    env=self.env, capture_output=True, text=True)
                self.assertEqual(route.returncode, 2, route.stderr)
                self.assertIn("pool_config_retired_pool", route.stderr)

    def test_pro_refuses_regardless_of_any_reason_offered(self):
        # A caller cannot talk their way past the guard: even a plausible,
        # well-formed exception reason (the old escape hatch) changes nothing.
        for env_extra in (
            {},
            {"OMP_MODEL_SELECTION_REASON": "Flash could not resolve the specific concurrency finding"},
            {"OMP_MODEL_SELECTION_REASON": "adversarial review requires it"},
        ):
            with self.subTest(env_extra=env_extra):
                result = self.guard(PRO, env_extra)
                self.assertEqual(result.returncode, 2)
                self.assertIn("gemini_pro_refused", result.stderr)

        # And the same holds at the real dispatcher boundary, not just the
        # bare guard function.
        env = dict(self.env,
                   OMP_MODEL_SELECTION_REASON="Flash could not resolve the specific concurrency finding")
        result = subprocess.run(
            ["bash", str(ROOT / "scripts/lane-launch.sh"), "--scratch", str(self.root / "scratch"),
             "--kind", "review", "--id", "R", "--round", "1", str(ROOT), PRO, "high", "brief",
             str(self.root / "result.json")],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("gemini_pro_refused", result.stderr)
        self.assert_only_git_read_forms()

    def test_wrapper_reaches_model_launch_for_flash_but_never_for_pro(self):
        common = self.root / "common"
        common.mkdir()
        git = self.root / "bin" / "git"
        real_git = subprocess.run(["sh", "-c", "command -v git"], capture_output=True,
                                  text=True, env=dict(os.environ)).stdout.strip()
        git.write_text('#!/bin/sh\ncase "$*" in\n'
                       '  *"rev-parse --git-common-dir") printf "%s\\n" "$TEST_COMMON"; exit 0 ;;\n'
                       'esac\nexec "' + real_git + '" "$@"\n')
        # Lane roots must be linked worktrees (outside /tmp), so build a real one.
        wt_base = tempfile.TemporaryDirectory(prefix=".test-model-selection-", dir=ROOT)
        self.addCleanup(wt_base.cleanup)
        genv = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
                    GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
        primary = Path(wt_base.name).resolve() / "primary"
        primary.mkdir()
        wt = Path(wt_base.name).resolve() / "wt"
        for args in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "i"],
                     ["worktree", "add", "-q", "-b", "w", str(wt)]):
            subprocess.run([real_git, "-C", str(primary), *args], check=True, env=genv,
                           capture_output=True)
        codex = self.root / "bin" / "codex"
        codex.write_text(
            '#!/bin/sh\ncase "$*" in\n'
            '  *lane-probe*) echo probe_exit=1; echo wt_probe_exit=1; echo common_probe_exit=1 ;;\n'
            '  *) printf "model-launched\\n" >> "$CALL_MARKER"\n'
            '     cat "$TEST_RETURN" ;;\n'
            'esac\n'
        )
        # The pick line reads `omp usage` once per launch; an unreadable meter is
        # not a model launch, so it must not count as one.
        omp = self.root / "bin" / "omp"
        omp.write_text('#!/bin/sh\n[ "$1" = usage ] && exit 1\n'
                       'printf "%s\\n" "$0" >> "$CALL_MARKER"\nexit 91\n')
        catalog = self.root / "models.json"
        catalog.write_text('{"models":[{"selector":"' + FLASH + '","contextWindow":1000000}]}')
        brief = self.root / "brief.txt"
        brief.write_text("Review the isolated fixture.")
        base_env = dict(self.env, TEST_COMMON=str(common),
                         TEST_RETURN=str(ROOT / "scripts/tests/fixtures/lane-result-completed.jsonl"),
                         LANE_LAUNCH_MODELS_JSON=str(catalog))
        config_home = Path(self.env["HOME"]) / ".config"
        base_env["XDG_CONFIG_HOME"] = str(config_home)

        # Flash: the wrapper reaches the real model launch.
        result = subprocess.run(
            ["bash", str(ROOT / "scripts/lane-launch.sh"), "--scratch", str(self.root / "scratch"),
             "--kind", "review", "--id", "R", "--round", "1", str(wt), FLASH, "high",
             str(brief), str(self.root / "result.json")],
            env=base_env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.marker.read_text(), "model-launched\n")

        # Pro: the wrapper never gets there, even through the identical
        # plumbing (same worktree, same catalog helper, same codex shim).
        self.marker.unlink()
        result = subprocess.run(
            ["bash", str(ROOT / "scripts/lane-launch.sh"), "--scratch", str(self.root / "scratch"),
             "--kind", "review", "--id", "R", "--round", "1", str(ROOT), PRO, "high",
             str(brief), str(self.root / "result2.json")],
            env=base_env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("gemini_pro_refused", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_family_match_refuses_multiple_pro_versions_not_one_literal(self):
        for model in (
            "google-antigravity/gemini-2.5-pro",
            "google-antigravity/gemini-3.1-pro",
            "google-antigravity/gemini-9.9-pro-preview",
        ):
            with self.subTest(model=model):
                result = self.guard(model)
                self.assertEqual(result.returncode, 2)
                self.assertIn("gemini_pro_refused", result.stderr)

    def test_other_ids_are_unaffected(self):
        for model in (
            FLASH,
            "xai-oauth/grok-4.6",
            "openai-codex/gpt-5.6-sol",
            # Contains "pro" as a substring, but is neither Gemini nor Pro:
            # the match is scoped to the family, not a loose "pro" grep.
            "openai-codex/gpt-5.6-professional-preview",
        ):
            with self.subTest(model=model):
                result = self.guard(model)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_refusal_names_the_policy_token_not_a_replacement_model(self):
        # The closure's refusal carries its token only; the guard holds no model name.
        result = self.guard(PRO)
        self.assertEqual(result.returncode, 2)
        self.assertIn("gemini_pro_refused", result.stderr)
        self.assertNotIn(FLASH, result.stderr)

    def test_case_insensitive_matching_refuses_mixed_and_upper_case_pro_ids(self):
        for model in (
            "google-antigravity/Gemini-3.1-Pro",
            "GOOGLE-ANTIGRAVITY/GEMINI-3.1-PRO",
            "google-antigravity/gemini-3.1-PRO",
        ):
            with self.subTest(model=model):
                result = self.guard(model)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("gemini_pro_refused", result.stderr)

    def test_bare_id_without_provider_prefix_is_refused(self):
        result = self.guard("gemini-3.1-pro")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("gemini_pro_refused", result.stderr)

    def test_leading_and_trailing_whitespace_is_trimmed_before_matching(self):
        for model in (
            "  google-antigravity/gemini-3.1-pro",
            "google-antigravity/gemini-3.1-pro  ",
            "  google-antigravity/gemini-3.1-pro  ",
            "\tgemini-3.1-pro",
        ):
            with self.subTest(model=repr(model)):
                result = self.guard(model)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("gemini_pro_refused", result.stderr)
        # The policy match trims, but an engine token carries no whitespace: a
        # padded legitimate id refuses by name rather than dispatching.
        result = self.guard("  " + FLASH + "  ")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("lane_engine_request_invalid", result.stderr)


if __name__ == "__main__":
    unittest.main()
