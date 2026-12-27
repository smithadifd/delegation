#!/usr/bin/env python3
"""lane-launch.sh: --work-kind resolution through the pool configuration.

Every call runs against PATH shims for git, codex and omp. Dry runs never call
codex or omp; the one live run reaches only the codex shim, which replays a
recorded completed-lane event stream.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unicodedata
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lane_engine_identity import (  # noqa: E402
    GIT_READ_FORMS, POOL_BASELINE_EXAMPLE, declare_scratch_engine, install_pool_baseline,
    install_scratch_guard,
)

LANE = ROOT / "scripts" / "lane-launch.sh"
MODEL_SELECTION = ROOT / "scripts" / "model-selection.sh"
MODEL_IDENTITY = ROOT / "scripts" / "model-identity.sh"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
POOL_FIXTURES = ROOT / "skills" / "_lib" / "tests" / "fixtures" / "pool_config_toolkit"
PRO = "google-antigravity/gemini-3.1-pro"
FLASH = "google-antigravity/gemini-3.8-flash"
NATIVE_ROUTE_REFUSAL = "native_provider_route_refused"
WORK_KIND_MODEL = ROOT / "scripts" / "work_kind_model.py"
# The files outside scripts/ that the launcher reads, copied into each tree.
TREE_SKILL_FILES = (
    "scripts/lanes/spawn_ledger.py",
    # the engine socket the guard asks reads its declaration through this file
    "skills/_lib/overrides.py",
    "skills/orchestrate/managed_hook_prereq.py",
)
# The engine door the launcher calls: the identity facade, the socket it loads,
# the launch reader, and the shared override reader the socket loads.
ENGINE_FILES = (
    "scripts/lane_engine_identity.py",
    "scripts/lane_engine.py",
    "scripts/lib/lane-launch-op.sh",
    "skills/_lib/overrides.py",
    "skills/orchestrate/managed_hook_prereq.py",
)
_SHARED_ENGINE: dict[str, object] = {}


def declare_engine(config_home: Path) -> Path:
    """Declare a pinned scratch engine in config_home; returns its repository folder.

    The repository is built once per run and shared; each caller gets its own
    declaration file pointing at it. The machine's declaration is never read.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_lane_engine_identity import declare_scratch_engine
    if "declaration" not in _SHARED_ENGINE:
        base = tempfile.TemporaryDirectory(prefix="lane-launch-engine-")
        folder = Path(base.name).resolve() / "engine"
        declaration = declare_scratch_engine(folder, Path(base.name) / "config", guard_home=Path(base.name))
        _SHARED_ENGINE.update(base=base, folder=folder, declaration=declaration.read_bytes())
    target = Path(config_home) / "harness-core" / "second-family-engine.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_SHARED_ENGINE["declaration"])
    return _SHARED_ENGINE["folder"]
# What the launcher printed, before --work-kind existed, for each identity
# scenario below. A lane with no work kind must still print exactly this.
# regenerate_work_kind_identity_goldens.py writes it; the header names the
# source revision and the command.
IDENTITY_GOLDEN = FIXTURES / "work_kind_identity" / "lane-launch.json"
# Stands in for skills/_lib/pool_config.py so each error class the resolver can
# meet is reachable. The messages are deliberately swapped (the validation
# failure reads like an undeclared work kind, and the other way round), so a
# mapping keyed off message text instead of the error type gets both wrong.
STUB_POOL_CONFIG = '''
class PoolConfigError(ValueError):
    pass


class WorkKindUndeclaredError(PoolConfigError):
    pass


def load_pool_config(override_path=None, *, defaults_path=None, model_selection_guard=None):
    return object()


def resolve_eligible_models(config, work_kind):
    if work_kind == "undeclared_kind":
        raise WorkKindUndeclaredError("pool config: stub eligible list failed validation")
    if work_kind == "fails_validation":
        raise PoolConfigError(
            "pool config: work kind 'fails_validation' is not declared in work_kinds")
    if work_kind == "empty_list":
        return ()
    if work_kind == "invalid_list":
        return ("",)
    raise AssertionError(work_kind)
'''


def write_registry_baseline(config_home: Path, qualified: tuple[tuple[str, str], ...]) -> None:
    """Qualify standard jobs plus each supplied pair in a temporary baseline."""
    defaults = json.loads(POOL_BASELINE_EXAMPLE.read_text())
    standard = tuple(
        (model["id"], kind["id"])
        for model in defaults["models"] for kind in defaults["work_kinds"]
    )
    records: dict[str, dict] = {}
    for model_id, kind in (*standard, *qualified):
        record = records.get(model_id) or {
            "id": model_id,
            "family": model_id.split("/", 1)[0] if "/" in model_id else "anthropic",
            "provider": model_id.split("/", 1)[0] if "/" in model_id else "anthropic",
            "billing": "quota",
            "data_use": {"decision": None, "source": "unscreened", "as_of": "2026-10-23"},
            "jobs": {},
            "cards": [],
        }
        record["jobs"][kind] = {"status": "qualified", "as_of": "2026-10-23", "card": None}
        records[model_id] = record
    target = config_home / "claude-toolkit" / "model-registry-defaults.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"version": 1, "models": list(records.values())}),
                      encoding="utf-8")


def checkout_fixture(test: unittest.TestCase, prefix: str) -> Path:
    parent = ROOT / ".pytest_cache"
    try:
        parent.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(prefix=prefix, dir=parent)
    except OSError as exc:
        raise RuntimeError(f"cannot create checker fixture under {parent}: {exc}") from exc
    test.addCleanup(temp.cleanup)
    return Path(temp.name).resolve()


class CheckerFixtureTests(unittest.TestCase):
    def test_python_fixture_creation_failure_is_loud(self):
        with patch.object(tempfile, "TemporaryDirectory", side_effect=OSError("fixture denied")):
            with self.assertRaisesRegex(RuntimeError, "cannot create checker fixture.*fixture denied"):
                checkout_fixture(self, "refused-")

    def test_shell_fixture_creation_failure_is_loud(self):
        with tempfile.TemporaryDirectory(prefix="fixture-failure-") as temp:
            shim = Path(temp) / "mktemp"
            shim.write_text("#!/bin/sh\nexit 1\n")
            shim.chmod(0o755)
            for name in ("test-lane-launch.sh", "test-lane-gitdir-envelope.sh"):
                with self.subTest(script=name):
                    result = subprocess.run(
                        ["bash", str(ROOT / "scripts/tests" / name)],
                        env=dict(os.environ, PATH=f"{temp}{os.pathsep}{os.environ['PATH']}"),
                        text=True, capture_output=True, timeout=30)
                    self.assertNotEqual(result.returncode, 0, "fixture creation failure continued")
                    self.assertIn("FAIL: cannot create checker fixture folder",
                                  result.stdout + result.stderr,
                                  "fixture creation failure did not stop loudly")


class LaneFixture:
    def qualify(self, *pairs: tuple[str, str]) -> None:
        """Qualify each (model id, work kind) pair in this fixture's home."""
        write_registry_baseline(self.home / ".config", pairs)

    @property
    def user_home(self) -> Path:
        """The fixture HOME: the same path as ``home``."""
        return self.home

    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin = root / "bin"
        self.home = root / "home"
        self.common = root / "common"
        self.scratch = root / "scratch"
        for path in (self.bin, self.home, self.common, self.scratch):
            path.mkdir()
        write_registry_baseline(self.home / ".config", ())
        # Every configured pool load reads the retired rule through the engine: the
        # fixture declares a scratch engine and installs the example pool baseline.
        self.engine_folder = declare_engine(self.home / ".config")
        install_pool_baseline(self.home / ".config")
        close_config = self.home / ".config" / "harness-core"
        close_config.mkdir(parents=True, exist_ok=True)
        for name in ("close-evidence.json", "close-roots.json", "close-paths-meter.json"):
            shutil.copy2(ROOT / "scripts/lanes/tests/fixtures/close-config" / name, close_config / name)
        self.calls = root / "calls.log"
        self.brief = root / "brief.md"
        self.brief.write_text("Review the isolated fixture.\n", encoding="utf-8")
        self.hook = install_scratch_guard(self.home)
        real_git = shutil.which("git") or "git"
        # The pinned engine's own repository is read by the facade with the real git.
        engine_passthrough = (f'#!/bin/sh\nif [ "$1" = -C ]; then case "$2" in "{self.engine_folder}"|'
                              f'"{self.engine_folder}"/*) exec "{real_git}" "$@" ;; esac; fi\n')
        self._executable("git", engine_passthrough +
                         'if [ -n "$TEST_REAL_GIT" ]; then exec "$TEST_REAL_GIT" "$@"; fi\n'
                         # the engine verification's three read forms reach the real git
                         'if [ "$1" = -C ]; then case "$3 $4" in '
                         '"rev-parse --show-toplevel"|"cat-file blob"|"cat-file -t") '
                         'exec "' + real_git + '" "$@" ;; esac; fi\n'
                         'if [ "$3" = rev-parse ] && [ "$4" = --git-common-dir ]; then '
                         'printf "%s\\n" "$TEST_COMMON"; exit 0; fi\n'
                         'if [ "$3" = rev-parse ] && [ "$4" = --git-dir ]; then '
                         'printf "%s\\n" "$TEST_COMMON"; exit 0; fi\nexit 0\n')
        self._executable("codex", '#!/bin/sh\nprintf "codex %s\\n" "$*" >>"$CALL_LOG"\n'
                         'case "$*" in *lane-probe*) echo probe_exit=1; echo wt_probe_exit=1; '
                         'echo common_probe_exit=1 ;; '
                         '*) cat "$TEST_RETURN" ;; esac\n')
        self._executable("omp", '#!/bin/sh\nprintf "omp %s\\n" "$*" >>"$CALL_LOG"\nexit 97\n')
        self.catalog = root / "models.json"
        self.catalog.write_text(json.dumps({"models": [
            {"selector": "xai-oauth/grok-4.6", "contextWindow": 262144},
            {"selector": "xai-oauth/grok-4.7", "contextWindow": 262144},
        ]}), encoding="utf-8")
        self.runs = 0

    def _executable(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    def run(self, *args: str, positionals: list[str] | None = None, dry_run: bool = True,
            script: Path = LANE, extra_env: dict[str, str] | None = None
            ) -> subprocess.CompletedProcess[str]:
        self.runs += 1
        out = str(self.root / f"result-{self.runs}.json")
        if positionals is None:
            positionals = [str(ROOT), "high", str(self.brief), out]
        argv = ["bash", str(script)]
        if dry_run:
            argv.append("--dry-run")
        argv += ["--scratch", str(self.scratch), "--kind", "review",
                 "--id", f"WK{self.runs}", "--round", "1", *args, *positionals]
        env = dict(os.environ, HOME=str(self.home), CALL_LOG=str(self.calls),
                   XDG_CONFIG_HOME=str(self.home / ".config"),
                   PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                   TEST_COMMON=str(self.common), LANE_LAUNCH_MODELS_JSON=str(self.catalog),
                   TEST_RETURN=str(FIXTURES / "lane-result-completed.jsonl"),
                   ROLL_HOOK=str(self.hook))
        env.pop("OMP_MODEL_SELECTION_REASON", None)
        env.update(extra_env or {})
        return subprocess.run(argv, env=env, text=True, capture_output=True, timeout=30,
                              check=False)

    def pool_override(self, name: str, document: object) -> Path:
        path = self.root / name
        path.write_text(document if isinstance(document, str) else json.dumps(document),
                        encoding="utf-8")
        return path


def isolated_launcher(root: Path, *, resolver_output: str | None = None,
                      pool_config_source: str | None = None) -> Path:
    """A copy of the launcher whose resolver (or the reader behind it) is a stub."""
    scripts = root / "isolated" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "lib").mkdir()
    shutil.copy2(ROOT / "scripts" / "lib" / "claimed-commit-check.sh",
                 scripts / "lib" / "claimed-commit-check.sh")
    for source in (LANE, MODEL_SELECTION, MODEL_IDENTITY, WORK_KIND_MODEL):
        shutil.copy2(source, scripts / source.name)
    # K8: a model id that is not Claude's reaches the guard's engine facade and its loads.
    for relative in ENGINE_FILES:
        target = root / "isolated" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, target)
    if resolver_output is not None:
        (scripts / WORK_KIND_MODEL.name).write_text(
            f"import sys\nsys.stdout.write({resolver_output!r})\n", encoding="utf-8")
    if pool_config_source is not None:
        lib = root / "isolated" / "skills" / "_lib"
        lib.mkdir(parents=True, exist_ok=True)
        (lib / "pool_config.py").write_text(pool_config_source, encoding="utf-8")
    return scripts / LANE.name


def linked_worktree(test: unittest.TestCase) -> tuple[Path, str]:
    """Build a linked worktree under the checkout for a live launch."""
    base = tempfile.TemporaryDirectory(prefix=".test-work-kind-", dir=ROOT)
    test.addCleanup(base.cleanup)
    real_git = shutil.which("git") or "git"
    genv = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
                GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    primary = Path(base.name).resolve() / "primary"
    primary.mkdir()
    wt = Path(base.name).resolve() / "wt"
    for args in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "i"],
                 ["worktree", "add", "-q", "-b", "w", str(wt)]):
        subprocess.run([real_git, "-C", str(primary), *args], check=True, env=genv,
                       capture_output=True)
    subprocess.run([real_git, "-C", str(primary), "config", "user.name", "t"], check=True, env=genv)
    subprocess.run([real_git, "-C", str(primary), "config", "user.email", "t@example.invalid"], check=True, env=genv)
    return wt, real_git


def receipt(result: subprocess.CompletedProcess[str], key: str) -> str:
    values = [line[len(key) + 1:] for line in result.stdout.splitlines()
              if line.startswith(key + "=")]
    return values[0] if len(values) == 1 else f"<{len(values)} {key} lines in {result.stdout!r}>"


def planned_model(result: subprocess.CompletedProcess[str]) -> str:
    for line in result.stdout.splitlines():
        if line.startswith("DRY-RUN codex "):
            words = line.split()
            return words[words.index("--model") + 1]
    return f"<no planned lane in {result.stdout!r}>"


class LaneWorkKindTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="lane-launch-work-kind-")
        self.addCleanup(temp.cleanup)
        self.lane = LaneFixture(Path(temp.name))

    def assertLaunched(self, result, condition: str) -> None:
        self.assertEqual(result.returncode, 0,
                         f"{condition}: expected the launch to proceed (exit 0), got "
                         f"{result.returncode}; stdout={result.stdout!r} stderr={result.stderr!r}")

    def assertRefused(self, result, token: str, condition: str) -> None:
        self.assertEqual(result.returncode, 2,
                         f"{condition}: expected a refusal (exit 2), got {result.returncode}; "
                         f"stdout={result.stdout!r} stderr={result.stderr!r}")
        self.assertIn(token, result.stderr,
                      f"{condition}: refusal must name {token}; stderr={result.stderr!r}")
        self.assertNotIn("DRY-RUN", result.stdout,
                         f"{condition}: a refused lane must plan nothing")
        self.assertFalse(self.lane.calls.exists(),
                         f"{condition}: a refused lane must never call codex or omp")

    def test_four_positionals_resolve_the_first_eligible_omp_entry(self) -> None:
        result = self.lane.run("--work-kind", "review")
        self.assertLaunched(result, "resolution: a no-model --work-kind lane must resolve "
                            "through the pool config")
        self.assertEqual(planned_model(result), "openai-codex/gpt-6.1-sol",
                         "resolution: a no-model --work-kind lane must plan the pool "
                         "config's first omp-drivable entry")
        self.assertEqual(receipt(result, "LANE_MODEL"), "openai-codex/gpt-6.1-sol")
        self.assertEqual(
            receipt(result, "LANE_MODEL_REASON"),
            "pool-config work_kind=review rank=2/2 harness=omp config=override "
            "skipped=claude-sonnet-5-5 policy=pace",
            "resolution: the receipt must carry the reason the model was chosen",
        )
        self.assertIn("\topenai-codex/gpt-6.1-sol\t", result.stdout,
                      "resolution: the ledger row must record the resolved model")

    def test_resolution_follows_a_user_pool_config_order(self) -> None:
        override = self.lane.pool_override("reordered.json", {
            "version": 1,
            "work_kinds": [{"id": "mechanical_build",
                            "models": ["openai-codex/gpt-5.6-sol", "xai-oauth/grok-4.6"]}],
        })
        shipped = self.lane.run("--work-kind", "mechanical_build")
        reordered = self.lane.run("--work-kind", "mechanical_build",
                                  "--pool-config", str(override))
        self.assertEqual(planned_model(shipped), "xai-oauth/grok-4.7",
                         "resolution: shipped defaults put grok first for mechanical_build")
        self.assertEqual(planned_model(reordered), "openai-codex/gpt-5.6-sol",
                         "resolution: the chosen model must follow the pool config document")
        self.assertIn("config=override", receipt(reordered, "LANE_MODEL_REASON"))

    def test_explicit_model_wins_and_is_labelled_caller_pinned(self) -> None:
        result = self.lane.run(
            "--work-kind", "review",
            positionals=[str(ROOT), "xai-oauth/grok-4.6", "high", str(self.lane.brief),
                         str(self.lane.root / "pinned.json")],
        )
        self.assertLaunched(result, "explicit model wins: a pinned model with a work kind must "
                            "launch")
        self.assertEqual(planned_model(result), "xai-oauth/grok-4.6",
                         "explicit model wins: a positional model must beat the work "
                         "kind's resolved model")
        self.assertEqual(receipt(result, "LANE_MODEL_REASON"), "caller-pinned",
                         "caller-pinned label: an explicit model must be receipted as "
                         "caller-pinned")

    def test_four_positionals_without_work_kind_is_still_a_usage_error(self) -> None:
        result = self.lane.run()
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)

    def test_live_lane_receipts_and_ledgers_the_resolved_model(self) -> None:
        wt, real_git = linked_worktree(self)
        result = self.lane.run(
            "--work-kind", "mechanical_build", dry_run=False,
            positionals=[str(wt), "high", str(self.lane.brief),
                         str(self.lane.root / "live-result.json")],
            extra_env={"TEST_REAL_GIT": real_git})
        self.assertLaunched(result, "resolution: a live no-model --work-kind lane must launch")
        self.assertEqual(receipt(result, "LANE_MODEL"), "xai-oauth/grok-4.7",
                         "resolution: the live receipt must name the resolved model")
        self.assertTrue(receipt(result, "LANE_MODEL_REASON").startswith(
            "pool-config work_kind=mechanical_build rank=1/3 harness=omp"))
        launches = [line for line in self.lane.calls.read_text().splitlines()
                    if "lane-probe" not in line and line != "omp usage"]
        self.assertEqual(len(launches), 1)
        self.assertIn("--model xai-oauth/grok-4.7 ", launches[0])
        ledger = (self.lane.scratch / "spawns.tsv").read_text().splitlines()
        self.assertEqual(ledger[-1].split("\t")[2], "xai-oauth/grok-4.7")

    def test_undeclared_work_kind_refuses_by_name(self) -> None:
        self.assertRefused(self.lane.run("--work-kind", "deployment"),
                           "lane_launch_work_kind_undeclared", "undeclared work kind refusal")

    def test_broken_pool_config_refuses_by_name(self) -> None:
        cases = {
            "not JSON": self.lane.pool_override("broken.json", "{not json"),
            "missing file": self.lane.root / "absent.json",
            "undeclared model": POOL_FIXTURES / "invalid-model.json",
        }
        for label, path in cases.items():
            with self.subTest(label):
                result = self.lane.run("--work-kind", "docs", "--pool-config", str(path))
                self.assertRefused(result, "lane_launch_pool_config_invalid",
                                   f"broken pool config refusal ({label})")
                self.assertIn("pool config: ", result.stderr)

    def test_no_drivable_eligible_model_refuses_by_name(self) -> None:
        override = self.lane.pool_override("claude-only.json", {
            "version": 1,
            "work_kinds": [{"id": "claude_only", "models": ["claude-sonnet-5-5"]}],
        })
        self.lane.qualify(("claude-sonnet-5-5", "claude_only"))
        self.assertRefused(
            self.lane.run("--work-kind", "claude_only", "--pool-config", str(override)),
            "lane_launch_work_kind_no_drivable_model", "no drivable model refusal")

    def test_unqualified_eligible_model_refuses_by_name(self) -> None:
        override = self.lane.pool_override("unqualified.json", {
            "version": 1,
            "work_kinds": [{"id": "unqualified_kind", "models": ["openai-codex/gpt-5.6-sol"]}],
        })
        self.assertRefused(
            self.lane.run("--work-kind", "unqualified_kind", "--pool-config", str(override)),
            "lane_launch_work_kind_unqualified", "registry qualifies no eligible model refusal")

    def test_empty_baseline_refuses_gating_even_with_a_pinned_model(self) -> None:
        baseline = self.lane.home / ".config/claude-toolkit/model-registry-defaults.json"
        baseline.write_text('{"version":1,"models":[]}', encoding="utf-8")
        for pinned in (False, True):
            with self.subTest(pinned=pinned):
                positionals = None if not pinned else [
                    str(ROOT), "openai-codex/gpt-6.1-sol", "high", str(self.lane.brief),
                    str(self.lane.root / "pinned-empty.json"),
                ]
                result = self.lane.run("--work-kind", "review", positionals=positionals)
                self.assertEqual(result.returncode, 2,
                                 "an empty registry must never authorize a gating model")
                self.assertIn("lane_launch_work_kind_unqualified", result.stderr)
                self.assertFalse(self.lane.calls.exists())

    def test_pool_config_without_work_kind_refuses(self) -> None:
        override = self.lane.pool_override("unused.json", {"version": 1})
        result = self.lane.run(
            "--pool-config", str(override),
            positionals=[str(ROOT), "xai-oauth/grok-4.6", "high", str(self.lane.brief),
                         str(self.lane.root / "unused.out")],
        )
        self.assertRefused(result, "lane_launch_pool_config_without_work_kind",
                           "pool config without work kind refusal")

    def test_missing_resolver_refuses_rather_than_launching(self) -> None:
        scripts = self.lane.root / "isolated" / "scripts"
        scripts.mkdir(parents=True)
        for source in (LANE, MODEL_SELECTION, MODEL_IDENTITY):
            shutil.copy2(source, scripts / source.name)
        (scripts / "lib").mkdir()
        shutil.copy2(ROOT / "scripts/lib/lane-launch-op.sh", scripts / "lib/lane-launch-op.sh")
        self.assertRefused(
            self.lane.run("--work-kind", "review", script=scripts / "lane-launch.sh"),
            "lane_launch_work_kind_unresolved", "unresolvable resolver refusal")

    def test_undeclared_error_type_refuses_as_undeclared(self) -> None:
        script = isolated_launcher(self.lane.root, pool_config_source=STUB_POOL_CONFIG)
        self.assertRefused(
            self.lane.run("--work-kind", "undeclared_kind", script=script),
            "lane_launch_work_kind_undeclared",
            "resolver error classes: the undeclared-work-kind error type maps to the "
            "undeclared refusal")

    def test_other_reader_error_refuses_as_pool_config_invalid(self) -> None:
        script = isolated_launcher(self.lane.root, pool_config_source=STUB_POOL_CONFIG)
        result = self.lane.run("--work-kind", "fails_validation", script=script)
        self.assertRefused(result, "lane_launch_pool_config_invalid",
                           "resolver error classes: any other reader error while resolving "
                           "maps to the pool-config-invalid refusal")
        self.assertNotIn("lane_launch_work_kind_undeclared", result.stderr)

    def test_empty_eligible_list_refuses_as_pool_config_invalid(self) -> None:
        script = isolated_launcher(self.lane.root, pool_config_source=STUB_POOL_CONFIG)
        self.assertRefused(
            self.lane.run("--work-kind", "empty_list", script=script),
            "lane_launch_pool_config_invalid",
            "resolver error classes: an empty eligible list maps to the pool-config-invalid "
            "refusal")

    def test_invalid_eligible_list_refuses_as_pool_config_invalid(self) -> None:
        script = isolated_launcher(self.lane.root, pool_config_source=STUB_POOL_CONFIG)
        self.assertRefused(
            self.lane.run("--work-kind", "invalid_list", script=script),
            "lane_launch_pool_config_invalid",
            "resolver error classes: an eligible list holding an empty model id maps to the "
            "pool-config-invalid refusal")

    def test_resolver_output_with_two_lines_is_refused(self) -> None:
        script = isolated_launcher(
            self.lane.root,
            resolver_output="openai-codex/gpt-5.6-sol\tpool-config stub\nsecond line\n")
        result = self.lane.run("--work-kind", "review", script=script)
        self.assertRefused(result, "lane_launch_work_kind_unresolved",
                           "malformed resolver output: two lines on exit 0 must refuse, not "
                           "launch the first")
        self.assertIn("malformed work-kind resolver output", result.stderr)

    def test_resolver_output_with_an_empty_model_is_refused(self) -> None:
        outputs = {
            "empty model": "\tpool-config stub\n",
            "empty model, two fields after it": "\tpool-config stub\tsecond field\n",
        }
        for index, (label, output) in enumerate(outputs.items()):
            with self.subTest(label):
                script = isolated_launcher(self.lane.root / f"empty-{index}",
                                           resolver_output=output)
                result = self.lane.run("--work-kind", "review", script=script)
                self.assertRefused(result, "lane_launch_work_kind_unresolved",
                                   f"malformed resolver output ({label}): an empty model on "
                                   "exit 0 must refuse")
                self.assertIn("malformed work-kind resolver output", result.stderr)

    def test_resolved_gemini_pro_is_refused(self) -> None:
        override = self.lane.pool_override("pro-first.json", {
            "version": 1,
            "models": [{"id": PRO, "pool": "google-antigravity-gemini"}],
            "work_kinds": [{"id": "docs", "models": [PRO, "openai-codex/gpt-5.6-sol"]}],
        })
        self.lane.qualify((PRO, "docs"))
        self.assertRefused(
            self.lane.run("--work-kind", "docs", "--pool-config", str(override)),
            "gemini_pro_refused", "Gemini Pro refusal on the resolved path")

    def test_explicit_gemini_pro_with_a_work_kind_is_refused(self) -> None:
        result = self.lane.run(
            "--work-kind", "docs",
            positionals=[str(ROOT), PRO, "high", str(self.lane.brief),
                         str(self.lane.root / "pro.json")],
        )
        self.assertRefused(result, "gemini_pro_refused",
                           "Gemini Pro refusal on the caller-pinned path")

    def test_shipped_defaults_never_resolve_gemini_pro(self) -> None:
        defaults = json.loads(POOL_BASELINE_EXAMPLE.read_text())
        for work_kind in [entry["id"] for entry in defaults["work_kinds"]]:
            with self.subTest(work_kind=work_kind):
                result = self.lane.run("--work-kind", work_kind)
                self.assertLaunched(result, "shipped defaults: every work kind must resolve "
                                    "without Gemini Pro")
                chosen = receipt(result, "LANE_MODEL")
                self.assertNotIn("-pro", chosen)
                self.assertTrue(chosen == FLASH or "gemini" not in chosen,
                                "shipped defaults must never resolve a Gemini id other "
                                "than Flash")

    def test_native_provider_route_native_grok_passes(self) -> None:
        result = self.lane.run(positionals=[
            str(ROOT), "xai-oauth/grok-4.7", "high", str(self.lane.brief),
            str(self.lane.root / "native-grok.json"),
        ])
        self.assertLaunched(result, "native-provider route: xAI Grok must remain available")
        self.assertEqual(planned_model(result), "xai-oauth/grok-4.7")
        self.assertNotIn(NATIVE_ROUTE_REFUSAL, result.stderr)

    RETIRED_POOL_REFUSAL = "pool_config_retired_pool"

    def test_native_provider_route_pinned_opencode_grok_is_refused(self) -> None:
        result = self.lane.run(positionals=[
            str(ROOT), "opencode-go/grok-4.7", "high", str(self.lane.brief),
            str(self.lane.root / "opencode-grok.json"),
        ])
        self.assertIn(
            self.RETIRED_POOL_REFUSAL, result.stderr,
            "retired pool: caller-pinned OpenCode Go Grok must name the refusal",
        )
        self.assertRefused(
            result, self.RETIRED_POOL_REFUSAL,
            "retired pool: caller-pinned OpenCode Go Grok is a retired lane",
        )

    def test_native_provider_route_resolved_opencode_grok_is_refused(self) -> None:
        model = "opencode-go/grok-4.7"
        override = self.lane.pool_override("opencode-grok-first.json", {
            "version": 1,
            "models": [
                {"id": model, "pool": "opencode-go"},
                {"id": "openai-codex/gpt-5.6-sol", "pool": "openai-codex"},
            ],
            "work_kinds": [{
                "id": "docs",
                "models": [model, "openai-codex/gpt-5.6-sol"],
            }],
        })
        self.lane.qualify((model, "docs"))
        result = self.lane.run("--work-kind", "docs", "--pool-config", str(override))
        self.assertIn(
            self.RETIRED_POOL_REFUSAL, result.stderr,
            "retired pool: a pool config naming OpenCode Go must name the refusal",
        )
        self.assertRefused(
            result,
            self.RETIRED_POOL_REFUSAL,
            "retired pool: a pool config naming OpenCode Go is refused",
        )

    def test_native_provider_route_other_native_families_are_refused(self) -> None:
        for model in (
            "opencode-go/gpt-5.6-luna",
            "opencode-go/gemini-3.8-flash",
            "opencode-go/claude-haiku-5-5",
        ):
            with self.subTest(model=model):
                result = self.lane.run(positionals=[
                    str(ROOT), model, "high", str(self.lane.brief),
                    str(self.lane.root / "duplicate.json"),
                ])
                self.assertRefused(
                    result, self.RETIRED_POOL_REFUSAL,
                    f"retired pool: {model} is refused with the retired pool",
                )

    def test_native_provider_route_non_native_families_pass(self) -> None:
        for model in (
            "opencode-go/glm-5.3-flash",
            "opencode-go/kimi-k2.7-code",
            "opencode-go/minimax-m3",
        ):
            with self.subTest(model=model):
                result = self.lane.run(positionals=[
                    str(ROOT), model, "high", str(self.lane.brief),
                    str(self.lane.root / "allowed.json"),
                ])
                self.assertRefused(
                    result, self.RETIRED_POOL_REFUSAL,
                    f"retired pool: {model} was once allowed and is now refused",
                )

    def test_native_provider_route_normalizes_case_and_whitespace(self) -> None:
        result = self.lane.run(positionals=[
            str(ROOT), "  OpenCode-Go/Grok-4.7 ", "high", str(self.lane.brief),
            str(self.lane.root / "normalized.json"),
        ])
        self.assertIn(
            self.RETIRED_POOL_REFUSAL, result.stderr,
            "retired pool: normalized mixed-case selector must name the refusal",
        )
        self.assertRefused(
            result, self.RETIRED_POOL_REFUSAL,
            "retired pool: matching trims whitespace and ignores case",
        )

    def test_native_provider_route_shipped_defaults_never_resolve_a_duplicate(self) -> None:
        defaults = json.loads(POOL_BASELINE_EXAMPLE.read_text())
        for work_kind in [entry["id"] for entry in defaults["work_kinds"]]:
            with self.subTest(work_kind=work_kind):
                result = self.lane.run("--work-kind", work_kind)
                self.assertLaunched(
                    result,
                    "native-provider route: shipped defaults must not resolve a duplicate",
                )
                self.assertNotIn(NATIVE_ROUTE_REFUSAL, result.stderr)


SOL = "openai-codex/gpt-6.1-sol"
GROK = "xai-oauth/grok-4.6"
UNRECORDED_REFUSAL = "lane_launch_pinned_model_unrecorded"
UNQUALIFIED_REFUSAL = "lane_launch_work_kind_unqualified"


def write_registry_statuses(config_home: Path, statuses: dict[str, dict[str, str]]) -> None:
    """A baseline holding exactly these records: model id -> {work kind: status}."""
    records = []
    for model_id, jobs in statuses.items():
        provider = model_id.split("/", 1)[0] if "/" in model_id else "anthropic"
        records.append({
            "id": model_id, "family": provider, "provider": provider, "billing": "quota",
            "data_use": {"decision": None, "source": "unscreened", "as_of": "2026-10-23"},
            "jobs": {kind: {"status": status, "as_of": "2026-10-23", "card": None}
                     for kind, status in jobs.items()},
            "cards": [],
        })
    target = config_home / "claude-toolkit" / "model-registry-defaults.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"version": 1, "models": records}), encoding="utf-8")


class PinnedModelQualificationTests(unittest.TestCase):
    """With --work-kind, a caller-pinned model is checked against the registry.

    Every registry here lets the automatic pick succeed (review resolves Sol,
    docs resolves Flash), so the resolver's own exit 7 cannot fire first and
    hide the pinned check.
    """

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="lane-launch-pinned-")
        self.addCleanup(temp.cleanup)
        self.lane = LaneFixture(Path(temp.name))

    def registry(self, pinned: dict[str, str] | None, model: str = GROK) -> None:
        statuses = {SOL: {"review": "qualified", "docs": "qualified"},
                    FLASH: {"docs": "qualified"}}
        if pinned is not None:
            statuses[model] = pinned
        write_registry_statuses(self.lane.home / ".config", statuses)

    def pinned(self, work_kind: str | None, model: str, *, dry_run: bool = True,
               script: Path = LANE, extra: tuple[str, ...] = ()):
        flags = (("--work-kind", work_kind) if work_kind is not None else ()) + extra
        return self.lane.run(
            *flags, dry_run=dry_run, script=script,
            positionals=[str(ROOT), model, "high", str(self.lane.brief),
                         str(self.lane.root / f"pinned-{self.lane.runs + 1}.json")])

    def assertAutomaticPickSucceeds(self, work_kind: str) -> None:
        result = self.lane.run("--work-kind", work_kind)
        self.assertEqual(result.returncode, 0,
                         f"fixture: the automatic pick for {work_kind} must succeed so the "
                         f"pinned check is what refuses; stderr={result.stderr!r}")
        # This probe is not the launch under test; drop any stand-in call log
        # it left so the refusal assertions read only the pinned launch.
        self.lane.calls.unlink(missing_ok=True)

    def assertPinRefused(self, result, token: str, condition: str) -> None:
        self.assertEqual(result.returncode, 2,
                         f"{condition}: expected a refusal (exit 2), got {result.returncode}; "
                         f"stdout={result.stdout!r} stderr={result.stderr!r}")
        self.assertIn(token, result.stderr.splitlines(),
                      f"{condition}: refusal must name {token}; stderr={result.stderr!r}")
        self.assertNotIn("DRY-RUN", result.stdout, f"{condition}: a refused lane plans nothing")
        self.assertNotIn("LANE_PICK=", result.stdout,
                         f"{condition}: a refused lane prints no pick line")
        self.assertFalse(self.lane.calls.exists(),
                         f"{condition}: a refused lane must never call codex or omp")
        self.assertEqual(list(self.lane.scratch.iterdir()), [],
                         f"{condition}: a refused lane writes nothing to the scratch dir")
        self.assertEqual(sorted(p.name for p in self.lane.root.glob("*.done")), [],
                         f"{condition}: a refused lane writes no done file")

    def assertPinLaunched(self, result, model: str, condition: str) -> None:
        self.assertEqual(result.returncode, 0,
                         f"{condition}: expected the pinned lane to launch (exit 0), got "
                         f"{result.returncode}; stdout={result.stdout!r} stderr={result.stderr!r}")
        self.assertEqual(planned_model(result), model,
                         f"{condition}: the pinned model must be the planned one")
        self.assertNotIn(UNRECORDED_REFUSAL, result.stderr)
        self.assertNotIn(UNQUALIFIED_REFUSAL, result.stderr)

    def test_pinned_model_the_registry_bars_refuses_unqualified(self) -> None:
        cases = {
            "untested on a gating kind": {"review": "untested"},
            "failed on a gating kind": {"review": "failed"},
            "report-only on a gating kind": {"review": "report-only"},
            "no entry for the kind": {"docs": "qualified"},
        }
        for label, jobs in cases.items():
            for dry_run in (True, False):
                with self.subTest(label, dry_run=dry_run):
                    self.registry(jobs)
                    self.assertAutomaticPickSucceeds("review")
                    result = self.pinned("review", GROK, dry_run=dry_run)
                    self.assertPinRefused(
                        result, UNQUALIFIED_REFUSAL,
                        f"pinned check ({label}, dry_run={dry_run}): a pin the registry "
                        "bars for the work kind must refuse unqualified")
                    self.assertNotIn(UNRECORDED_REFUSAL, result.stderr)

    def test_pinned_untested_on_a_non_gating_kind_refuses_unqualified(self) -> None:
        self.registry({"docs": "untested"})
        self.assertAutomaticPickSucceeds("docs")
        self.assertPinRefused(self.pinned("docs", GROK), UNQUALIFIED_REFUSAL,
                              "pinned check: untested bars a pin on a non-gating kind too")

    def test_pinned_qualified_model_launches(self) -> None:
        self.registry({"review": "qualified"})
        result = self.pinned("review", GROK)
        self.assertPinLaunched(result, GROK, "pinned check: a qualified pin still launches")
        self.assertEqual(receipt(result, "LANE_MODEL_REASON"), "caller-pinned")

    def test_pinned_report_only_on_a_non_gating_kind_launches(self) -> None:
        self.registry({"docs": "report-only"})
        self.assertPinLaunched(self.pinned("docs", GROK), GROK,
                               "pinned check: report-only on a non-gating kind launches")

    def test_pinned_model_with_no_registry_record_refuses_unrecorded(self) -> None:
        for model in (GROK, "xai-oauth/grok-4.5"):
            for dry_run in (True, False):
                with self.subTest(model=model, dry_run=dry_run):
                    self.registry(None)
                    self.assertAutomaticPickSucceeds("review")
                    result = self.pinned("review", model, dry_run=dry_run)
                    self.assertPinRefused(
                        result, UNRECORDED_REFUSAL,
                        f"pinned check ({model}, dry_run={dry_run}): a pin with no "
                        "registry record must refuse unrecorded, before any write")
                    self.assertNotIn(UNQUALIFIED_REFUSAL, result.stderr)

    def test_without_work_kind_a_pinned_model_is_not_checked(self) -> None:
        registries = {
            "pin has no record": lambda: self.registry(None),
            "pin untested": lambda: self.registry({"review": "untested"}),
            "empty registry": lambda: write_registry_statuses(self.lane.home / ".config", {}),
        }
        for label, write in registries.items():
            with self.subTest(label):
                write()
                result = self.pinned(None, GROK)
                self.assertPinLaunched(
                    result, GROK,
                    f"no work kind ({label}): a pinned model launches as it did before")
                self.assertNotIn("LANE_MODEL=", result.stdout)

    def test_resolver_refusals_keep_their_token_with_a_pinned_model(self) -> None:
        claude_only = self.lane.pool_override("claude-only.json", {
            "version": 1,
            "work_kinds": [{"id": "claude_only", "models": ["claude-sonnet-5-5"]}],
        })
        unqualified = self.lane.pool_override("unqualified.json", {
            "version": 1,
            "work_kinds": [{"id": "unqualified_kind", "models": ["openai-codex/gpt-5.6-sol"]}],
        })
        broken = self.lane.pool_override("broken.json", "{not json")
        # The pin itself is qualified wherever the kind is declared, so only the
        # resolver's own refusal can stop each launch.
        cases = {
            "exit 3, pool config invalid": (
                "docs", ("--pool-config", str(broken)), (),
                "lane_launch_pool_config_invalid"),
            "exit 4, undeclared work kind": (
                "deployment", (), (), "lane_launch_work_kind_undeclared"),
            "exit 5, no drivable model": (
                "claude_only", ("--pool-config", str(claude_only)),
                ((GROK, "claude_only"), ("claude-sonnet-5-5", "claude_only")),
                "lane_launch_work_kind_no_drivable_model"),
            "exit 7, no eligible model qualified": (
                "unqualified_kind", ("--pool-config", str(unqualified)),
                ((GROK, "unqualified_kind"),), UNQUALIFIED_REFUSAL),
        }
        for label, (work_kind, extra, qualified, token) in cases.items():
            with self.subTest(label):
                self.lane.qualify(*qualified)
                result = self.pinned(work_kind, GROK, extra=extra)
                self.assertPinRefused(result, token,
                                      f"resolver refusal with a pin ({label})")
                self.assertNotIn(UNRECORDED_REFUSAL, result.stderr)

    def test_pinned_dispatch_refusals_win_over_the_pinned_check(self) -> None:
        self.registry(None)
        cases = {
            "Gemini Pro": (PRO, "gemini_pro_refused"),
            "retired pool": ("opencode-go/grok-4.7", "pool_config_retired_pool"),
        }
        for label, (model, token) in cases.items():
            with self.subTest(label):
                result = self.pinned("docs", model)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(token, result.stderr,
                              f"dispatch refusal ({label}): the existing refusal must win "
                              f"over the pinned check; stderr={result.stderr!r}")
                self.assertNotIn(UNRECORDED_REFUSAL, result.stderr,
                                 f"dispatch refusal ({label}): the pinned check must run "
                                 "after the dispatch refusals")
                self.assertFalse(self.lane.calls.exists())

    def test_unreadable_registry_with_a_pinned_model_refuses_pool_config_invalid(self) -> None:
        baseline = self.lane.home / ".config/claude-toolkit/model-registry-defaults.json"
        baseline.write_text("{not json", encoding="utf-8")
        self.assertPinRefused(self.pinned("review", GROK), "lane_launch_pool_config_invalid",
                              "unreadable registry with a pinned model")

    def test_pinned_check_exit_mapping(self) -> None:
        """The pinned path's own mapping, through a resolver stub whose pick
        succeeds and whose check mode exits with each status in turn."""
        cases = {
            "exit 3 refuses pool config invalid": (3, "", "lane_launch_pool_config_invalid"),
            "exit 7 refuses unqualified": (7, "", UNQUALIFIED_REFUSAL),
            "exit 8 refuses unrecorded": (8, "", UNRECORDED_REFUSAL),
            "exit 9 refuses unresolved": (9, "", "lane_launch_work_kind_unresolved"),
            "exit 0 with output refuses unresolved": (
                0, "openai-codex/gpt-6.1-sol\tstub\n", "lane_launch_work_kind_unresolved"),
        }
        for index, (label, (rc, out, token)) in enumerate(cases.items()):
            with self.subTest(label):
                script = isolated_launcher(self.lane.root / f"stub-{index}")
                (script.parent / WORK_KIND_MODEL.name).write_text(
                    "import sys\n"
                    "if '--check-model' in sys.argv:\n"
                    f"    sys.stdout.write({out!r})\n"
                    f"    sys.exit({rc})\n"
                    "sys.stdout.write('openai-codex/gpt-6.1-sol\\tpool-config stub\\n')\n",
                    encoding="utf-8")
                self.assertPinRefused(self.pinned("review", GROK, script=script), token,
                                      f"pinned exit mapping ({label})")

    def test_pinned_check_passing_stub_launches(self) -> None:
        script = isolated_launcher(self.lane.root / "stub-pass")
        (script.parent / WORK_KIND_MODEL.name).write_text(
            "import sys\n"
            "if '--check-model' in sys.argv:\n"
            "    sys.exit(0)\n"
            "sys.stdout.write('openai-codex/gpt-6.1-sol\\tpool-config stub\\n')\n",
            encoding="utf-8")
        self.assertPinLaunched(self.pinned("review", GROK, script=script), GROK,
                               "pinned exit mapping: a silent exit 0 launches")


class WorkKindModelCheckModeTests(unittest.TestCase):
    """work_kind_model.py --check-model, called directly."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="work-kind-check-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.config_home = self.home / ".config"
        # The pick loads the pool config, which reads its policy through the engine:
        # declare a scratch engine and install the example pool baseline.
        declare_scratch_engine(self.home / "engine", self.config_home)
        install_pool_baseline(self.config_home)

    def check(self, work_kind: str, model: str, *extra: str):
        env = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.config_home))
        return subprocess.run(
            [sys.executable, "-I", str(WORK_KIND_MODEL), "--work-kind", work_kind,
             "--harness", "omp", *extra, "--check-model", model],
            env=env, text=True, capture_output=True, timeout=30, check=False)

    def test_statuses(self) -> None:
        cases = {
            "qualified on a gating kind": ("review", {"review": "qualified"}, 0),
            "report-only on a non-gating kind": ("docs", {"docs": "report-only"}, 0),
            "report-only on a gating kind": ("review", {"review": "report-only"}, 7),
            "untested": ("review", {"review": "untested"}, 7),
            "failed": ("docs", {"docs": "failed"}, 7),
            "no entry": ("review", {"docs": "qualified"}, 7),
            "no record": ("review", None, 8),
        }
        for label, (work_kind, jobs, expected) in cases.items():
            with self.subTest(label):
                statuses = {SOL: {"review": "qualified"}}
                if jobs is not None:
                    statuses[GROK] = jobs
                write_registry_statuses(self.config_home, statuses)
                result = self.check(work_kind, GROK)
                self.assertEqual(result.returncode, expected,
                                 f"check mode ({label}): expected exit {expected}; "
                                 f"stderr={result.stderr!r}")
                self.assertEqual(result.stdout, "", f"check mode ({label}) prints nothing")
                if expected == 8:
                    self.assertIn("holds no record of the pinned model", result.stderr)
                if expected == 7:
                    self.assertIn("does not qualify the pinned model", result.stderr)

    def test_unreadable_registry_is_exit_3(self) -> None:
        target = self.config_home / "claude-toolkit" / "model-registry-defaults.json"
        target.parent.mkdir(parents=True)
        target.write_text("{not json", encoding="utf-8")
        result = self.check("review", GROK)
        self.assertEqual(result.returncode, 3,
                         f"check mode: an unreadable registry must be exit 3; "
                         f"stderr={result.stderr!r}")
        self.assertEqual(result.stdout, "")

    def test_undeclared_work_kind_is_exit_4(self) -> None:
        write_registry_statuses(self.config_home, {GROK: {"review": "qualified"}})
        self.assertEqual(self.check("deployment", GROK).returncode, 4)

    def test_served_catalog_is_refused_with_check_mode(self) -> None:
        write_registry_statuses(self.config_home, {GROK: {"review": "qualified"}})
        result = self.check("review", GROK, "--served-catalog", str(self.home / "c.json"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--check-model takes no --served-catalog", result.stderr)


# name -> (lane kind, model, thinking, worktree under the fixture root or None
# for this repository, expected exit status)
IDENTITY_SCENARIOS = {
    "review lane, five positionals": ("review", "xai-oauth/grok-4.6", "high", None, 0),
    "build lane, five positionals": ("build", "openai-codex/gpt-5.6-sol", "medium", None, 0),
    "explicit Gemini Pro refuses": ("review", PRO, "high", None, 2),
    "unresolvable worktree refuses": ("review", "xai-oauth/grok-4.6", "high", "absent", 2),
}

# Values that differ per run or per checkout, each replaced by a named
# placeholder. The same substitutions are applied when the golden is recorded
# and when it is checked. Paths first, then the patterns below.
FIXTURE_ROOT_PLACEHOLDER = b"<FIXTURE-ROOT>"
REPOSITORY_ROOT_PLACEHOLDER = b"<REPOSITORY-ROOT>"
IDENTITY_NORMALIZATIONS = (
    ("per-run OMP config",
     re.compile(rb" --config <FIXTURE-ROOT>/result\.omp-config\.yml"),
     b""),
    ("review destructive-command guard",
     re.compile(rb" --hook <FIXTURE-ROOT>/ho" + rb"me/\.claude/hooks/destructive-command-guard\.omp-hook\.mjs"),
     b""),
    ("review receipt-store carve-out",
     re.compile(rb'\\,\\ \\"<FIXTURE-ROOT>/scratch/receipts\\"=\\"read\\"'),
     b""),
    ("review read-only git common dir",
     re.compile(rb'\\"<FIXTURE-ROOT>/common\\"=\\"read\\"'),
     b'\\\\"<FIXTURE-ROOT>/common\\\\"=\\\\"write\\\\"'),
    ("review sandbox cwd is the hand-back dir",
     re.compile(rb"(?<=codex sandbox -C )<FIXTURE-ROOT>/scratch/handback/ID1-r1(?= )"),
     b"<REPOSITORY-ROOT>"),
    ("dispatch-record carve-out",
     re.compile(rb'\\,\\ \\"<FIXTURE-ROOT>/scratch/dispatch\\"=\\"read\\"'),
     b""),
    ("review neutral-folder carve-out",
     re.compile(rb'\\,\\ \\"<FIXTURE-ROOT>/scratch/neutral\\"=\\"read\\"'),
     b""),
    ("review lane starts in a fresh directory in the hand-back dir",
     re.compile(rb"(?<= --cwd )<FIXTURE-ROOT>/scratch/handback/ID1-r1/cwd-XXXXXXXX(?= )"),
     b"<REPOSITORY-ROOT>"),
    ("review lane loads no rules",
     re.compile(rb" --no-rules(?= )"),
     b""),
    ("dry-run ledger timestamp",
     re.compile(rb"(?<=DRY-RUN ledger )\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"),
     b"<UTC-TIMESTAMP>"),
)


def path_forms(path: Path) -> list[str]:
    """The resolved form first: on macOS it is /private/var/..., which holds the
    unresolved /var/... form as a substring."""
    forms = [os.path.realpath(path)]
    if str(path) not in forms:
        forms.append(str(path))
    return forms


def path_substitutions(root: Path) -> list[tuple[str, bytes, bytes]]:
    """The "fixture root" substitution (one run's temporary directory), then the
    "repository root" one (the checkout the lane is pointed at)."""
    return ([("fixture root", os.fsencode(form), FIXTURE_ROOT_PLACEHOLDER)
             for form in path_forms(root)]
            + [("repository root", os.fsencode(form), REPOSITORY_ROOT_PLACEHOLDER)
               for form in path_forms(ROOT)])


def normalize_identity_output(data: bytes, root: Path) -> bytes:
    for _name, old, new in path_substitutions(root):
        data = data.replace(old, new)
    for _name, pattern, replacement in IDENTITY_NORMALIZATIONS:
        data = pattern.sub(replacement, data)
    return data


def run_identity_scenario(work: Path, launcher: bytes, kind: str, model: str, thinking: str,
                          worktree: str | None) -> tuple[int, bytes, bytes]:
    """Run one launcher (given as bytes) in a fresh copy of the tree under work.

    Returns the exit status and the normalized stdout and stderr.
    """
    root = Path(tempfile.mkdtemp(prefix="run-", dir=work))
    tree = root / "tree"
    shutil.copytree(ROOT / "scripts", tree / "scripts",
                    ignore=shutil.ignore_patterns("tests", "dev", "__pycache__"))
    for relative in TREE_SKILL_FILES:
        (tree / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, tree / relative)
    script = tree / "scripts" / LANE.name
    script.write_bytes(launcher)
    script.chmod(0o755)
    lane = LaneFixture(root)
    checker = root / "checker.py"
    checker.write_text("pass\n", encoding="utf-8")
    lane.catalog.write_text(json.dumps({"models": [
        {"selector": "xai-oauth/grok-4.6", "contextWindow": 262144},
        {"selector": "openai-codex/gpt-5.6-sol", "contextWindow": 1000000},
    ]}), encoding="utf-8")
    wt = root / "worktree" if worktree is None else root / worktree
    if worktree is None:
        wt.mkdir()
    argv = ["bash", str(script), "--dry-run", "--scratch", str(lane.scratch),
            "--kind", kind, "--id", "ID1", "--round", "1",
            str(wt), model, thinking, str(lane.brief), str(root / "result.json")]
    if kind == "build":
        argv[2:2] = ["--return-check", str(checker)]
    env = dict(os.environ, HOME=str(lane.user_home), CALL_LOG=str(lane.calls),
               XDG_CONFIG_HOME=str(lane.user_home / ".config"),
               PATH=f"{lane.bin}{os.pathsep}{os.environ['PATH']}",
               TEST_COMMON=str(lane.common), LANE_LAUNCH_MODELS_JSON=str(lane.catalog),
               TEST_RETURN=str(FIXTURES / "lane-result-completed.jsonl"),
               ROLL_HOOK=str(lane.hook))
    env.pop("OMP_MODEL_SELECTION_REASON", None)
    env.pop("CLAUDE_SESSION_ID", None)
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    result = subprocess.run(argv, env=env, capture_output=True, timeout=30, check=False)
    return (result.returncode,
            normalize_identity_output(result.stdout.replace(os.fsencode(wt),
                                      REPOSITORY_ROOT_PLACEHOLDER), root),
            normalize_identity_output(result.stderr.replace(os.fsencode(wt),
                                      REPOSITORY_ROOT_PLACEHOLDER), root))


class NoWorkKindByteIdentityTests(unittest.TestCase):
    """A lane with no --work-kind preserves every earlier receipt byte.

    The done-file, wait-command and pick-line receipts and the spawn row's
    trailing `parent=unknown` field (no session id in this environment) are
    the allowed additions. After
    removing those lines, normalized stdout, stderr and exit status are compared byte for
    byte with IDENTITY_GOLDEN, the checked-in earlier-launcher record.
    """

    def setUp(self) -> None:
        self.work = checkout_fixture(self, "lane-launch-identity-")
        self.golden = json.loads(IDENTITY_GOLDEN.read_text(encoding="utf-8"))

    def test_no_work_kind_output_is_byte_identical_to_the_base_launcher(self) -> None:
        recorded = self.golden["scenarios"]
        self.assertEqual(sorted(recorded), sorted(IDENTITY_SCENARIOS),
                         f"byte-identity: {IDENTITY_GOLDEN.name} must record exactly the "
                         "identity scenarios; regenerate it with the command in its header")
        source = self.golden["source_commit"][:7]
        head = LANE.read_bytes()
        for name, (*scenario, expected_rc) in IDENTITY_SCENARIOS.items():
            with self.subTest(name):
                golden = recorded[name]
                rc, out, err = run_identity_scenario(self.work, head, *scenario)
                self.assertTrue(out or err, f"byte-identity ({name}): the run printed nothing")
                done_receipt = (
                    f"LANE_DONE_PATH=<FIXTURE-ROOT>/ID1-{scenario[0]}-r1.done\n"
                ).encode("utf-8")
                if expected_rc == 0:
                    self.assertEqual(out.count(done_receipt), 1,
                                     f"byte-identity ({name}): one done-file receipt")
                    out = out.replace(done_receipt, b"")
                    waits = re.findall(rb"^LANE_WAIT_COMMAND=[^\n]*\n", out, re.M)
                    self.assertEqual(len(waits), 1,
                                     f"byte-identity ({name}): one wait-command receipt")
                    out = out.replace(waits[0], b"")
                    picks = re.findall(rb"^LANE_PICK=[^\n]*\n", out, re.M)
                    self.assertEqual(len(picks), 1,
                                     f"byte-identity ({name}): one pick-line receipt")
                    out = out.replace(picks[0], b"")
                    retry_field = b"\tretry=0"
                    self.assertEqual(out.count(retry_field), 1,
                                     f"byte-identity ({name}): one retry field on the spawn row")
                    out = out.replace(retry_field, b"")
                    parent_field = b"\tparent=unknown\n"
                    self.assertEqual(out.count(parent_field), 1,
                                     f"byte-identity ({name}): one parent field on the spawn row")
                    out = out.replace(parent_field, b"\n")
                condition = (f"byte-identity ({name}): a lane with no --work-kind must "
                             f"preserve what the base launcher {source} printed "
                             f"({IDENTITY_GOLDEN.name})")
                self.assertEqual(out, "".join(golden["stdout"]).encode("utf-8"),
                                 f"{condition} on stdout")
                recorded_err = "".join(golden["stderr"]).encode("utf-8")
                if name == "explicit Gemini Pro refuses":
                    # The refusal's wording moved to the engine's closure, which names
                    # its token and no replacement model: compare the token only.
                    self.assertIn(b"gemini_pro_refused", recorded_err)
                    self.assertIn(b"lane_engine: gemini_pro_refused: ", err,
                                  f"{condition} on the refusal token")
                else:
                    self.assertEqual(err, recorded_err, f"{condition} on stderr")
                self.assertEqual(rc, golden["exit"], f"{condition}, with the same exit status")
                self.assertEqual(rc, expected_rc,
                                 f"byte-identity ({name}): the lane should exit {expected_rc}")


class ReturnCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.wt, self.real_git = linked_worktree(self)
        self.fixture = LaneFixture(checkout_fixture(self, "return-check-"))
        self.checker = self.fixture.root / "checker.py"
        self.log = self.fixture.root / "checker.json"
        self.checker.write_text(
            "import json, os, sys\nfrom pathlib import Path\n"
            "Path(os.environ['CHECK_LOG']).write_text(json.dumps(sys.argv))\n"
            "print('named check ran')\nraise SystemExit(1)\n", encoding="utf-8")
        self.base = subprocess.check_output(
            [self.real_git, "-C", str(self.wt), "rev-parse", "HEAD"], text=True).strip()
        self.env = {"TEST_REAL_GIT": self.real_git, "CHECK_LOG": str(self.log)}
        self.script = LANE

    def launch(self, *args: str, dry: bool = False):
        return self.fixture.run(
            "--kind", "build", "--base", self.base, *args, dry_run=dry,
            positionals=[str(self.wt), "xai-oauth/grok-4.6", "high",
                         str(self.fixture.brief), str(self.fixture.root / "result.json")],
            extra_env=self.env, script=self.script)

    def assert_refusal_line(self, token: str, stderr: str):
        self.assertTrue(
            any(line == token or line.startswith(f"{token}:")
                for line in stderr.splitlines()),
            f"missing refusal line {token!r} in stderr:\n{stderr}")

    def refuse(self, token: str, *args: str, dry: bool = False):
        scratch = self.fixture.scratch
        before = sorted(str(p.relative_to(scratch)) for p in scratch.rglob("*"))
        result = self.launch(*args, dry=dry)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assert_refusal_line(token, result.stderr)
        self.assertFalse(self.fixture.calls.exists(), "lane stand-in was called")
        self.assertFalse((self.fixture.root / f"WK{self.fixture.runs}-build-r1.done").exists())
        self.assertEqual(before, sorted(str(p.relative_to(scratch)) for p in scratch.rglob("*")),
                         "refusal wrote handback, base, launch note or spawn state")

    def test_undeclared(self):
        for dry in (False, True):
            with self.subTest(dry=dry):
                self.refuse("lane_launch_return_check_undeclared", dry=dry)

    def test_absent(self):
        unreadable = self.fixture.root / "unreadable.py"
        unreadable.write_text("pass\n")
        unreadable.chmod(0)
        self.addCleanup(unreadable.chmod, 0o600)
        for value in ("", str(self.fixture.root / "missing.py"),
                      str(unreadable), str(self.fixture.root)):
            for dry in (False, True):
                with self.subTest(value=value, dry=dry):
                    self.refuse("lane_launch_return_check_absent", "--return-check", value, dry=dry)

    def test_not_build(self):
        for kind in ("review", "blind"):
            for dry in (False, True):
                with self.subTest(kind=kind, dry=dry):
                    # No --base: that flag has its own build-only refusal.
                    result = self.fixture.run(
                        "--kind", kind, "--return-check", str(self.checker), dry_run=dry,
                        positionals=[str(self.wt), "xai-oauth/grok-4.6", "high",
                                     str(self.fixture.brief), str(self.fixture.root / "result.json")])
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assert_refusal_line("lane_launch_return_check_not_build", result.stderr)
                    self.assertFalse(self.fixture.calls.exists())
                    self.assertEqual(list(self.fixture.scratch.iterdir()), [])
                    self.assertFalse((self.fixture.root / f"WK{self.fixture.runs}-{kind}-r1.done").exists())

    def test_grammar(self):
        for args, diagnostic in (
            (("--return-check",), "--return-check needs a value"),
            (("--return-check", str(self.checker), "--return-check", str(self.checker)),
             "--return-check given more than once"),
        ):
            for dry in (False, True):
                with self.subTest(args=args, dry=dry):
                    # Put a missing operand last, after all positionals.
                    result = self.fixture.run(
                        "--kind", "build", dry_run=dry,
                        positionals=[str(self.wt), "xai-oauth/grok-4.6", "high",
                                     str(self.fixture.brief), str(self.fixture.root / "result.json"),
                                     *args], extra_env=self.env)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(diagnostic, result.stderr)
                    self.assertFalse(self.fixture.calls.exists())
                    self.assertEqual(list(self.fixture.scratch.iterdir()), [])
                    self.assertFalse((self.fixture.root / f"WK{self.fixture.runs}-build-r1.done").exists())

    def test_unconfined(self):
        self.check_roots(case_variant=False)

    def test_unconfined_casefold(self):
        self.check_roots(case_variant=True)

    def test_unconfined_hardlink_live(self):
        alias = self.wt / "checker-alias.py"
        alias.hardlink_to(self.checker)
        self.refuse("lane_launch_return_check_unconfined",
                    "--return-check", str(self.checker))
        self.assertFalse(self.log.exists(), "return checker was called")

    def test_unconfined_hardlink_dry_run(self):
        alias = self.wt / "checker-alias.py"
        alias.hardlink_to(self.checker)
        self.refuse("lane_launch_return_check_unconfined",
                    "--return-check", str(self.checker), dry=True)
        self.assertFalse(self.log.exists(), "return checker was called")

    def test_unconfined_unicode_normalization(self):
        root = self.fixture.root / "caf\u00e9"
        root.mkdir()
        target = root / "checker.py"
        target.write_text("pass\n")
        alias = root.with_name(unicodedata.normalize("NFD", root.name))
        if not alias.exists():
            # Normalization-sensitive filesystems still exercise the guard
            # through an NFD-spelled symlink to the writable NFC directory.
            alias.symlink_to(root, target_is_directory=True)
        self.assertTrue(alias.samefile(root))
        self.env["TMPDIR"] = str(root)
        for dry in (False, True):
            with self.subTest(dry=dry):
                self.refuse("lane_launch_return_check_unconfined",
                            "--return-check", str(alias / target.name), dry=dry)

    def check_roots(self, *, case_variant):
        common = self.wt.parent / "primary" / ".git"
        for name, root in (("worktree", self.wt), ("common", common),
                           ("handback", self.fixture.scratch / "handback"),
                           ("omp", self.fixture.home / ".omp")):
            for linked in (False, True):
                for dry in (False, True):
                    with self.subTest(root=name, linked=linked, dry=dry):
                        # The id changes on every fixture.run.
                        target_root = (root / f"WK{self.fixture.runs + 1}-r1"
                                       if name == "handback" else root)
                        target_root.mkdir(parents=True, exist_ok=True)
                        target = target_root / f"check-{linked}-{dry}.py"
                        target.write_text("pass\n")
                        if case_variant:
                            # resolve() preserves caller case on macOS. A separate
                            # case-variant directory on Linux tests the same
                            # conservative string comparison without a skip.
                            target_root = target_root.with_name(target_root.name.swapcase())
                            target_root.mkdir(parents=True, exist_ok=True)
                            target = target_root / target.name
                            target.write_text("pass\n")
                            if not target_root.samefile(root if name != "handback" else
                                    root / f"WK{self.fixture.runs + 1}-r1"):
                                self.addCleanup(shutil.rmtree, target_root, True)
                        path = target
                        if linked:
                            path = self.fixture.root / f"link-{name}-{dry}.py"
                            path.symlink_to(target)
                        self.refuse("lane_launch_return_check_unconfined",
                                    "--return-check", str(path), dry=dry)

    def test_unconfined_temp_roots(self):
        self.check_temp_roots(case_variant=False)

    def test_unconfined_temp_roots_casefold(self):
        self.check_temp_roots(case_variant=True)

    def check_temp_roots(self, *, case_variant):
        custom = self.fixture.root / "custom-temp"
        custom.mkdir()
        alias = self.fixture.root / "temp-alias"
        alias.symlink_to(custom, target_is_directory=True)
        roots = [("TMPDIR", custom), ("TMPDIR-realpath", alias),
                 ("/tmp", Path("/tmp")), ("/private/tmp", Path("/private/tmp")),
                 ("/var/folders", Path("/var/folders"))]
        if sys.platform != "darwin":
            # Exercise macOS-only grants through a scratch launcher on other
            # hosts, not a production admission seam or a skipped assertion.
            tree = self.fixture.root / "toolkit"
            scripts = tree / "scripts"
            scripts.mkdir(parents=True)
            for source in (ROOT / "scripts").iterdir():
                if source.name != LANE.name:
                    (scripts / source.name).symlink_to(source, target_is_directory=source.is_dir())
            (tree / "skills").symlink_to(ROOT / "skills", target_is_directory=True)
            source = LANE.read_text()
            mapped = []
            for name, root in roots:
                replacement = root if name.startswith("TMPDIR") else self.fixture.root / name.strip("/").replace("/", "-")
                replacement.mkdir(exist_ok=True)
                if not name.startswith("TMPDIR"):
                    source = source.replace(f'"{name}"', f'"{replacement}"')
                mapped.append((name, replacement))
            roots = mapped
            self.script = scripts / LANE.name
            self.script.write_text(source)
        for name, root in roots:
            parent = Path(tempfile.gettempdir()) if name == "/var/folders" and sys.platform == "darwin" else root
            with tempfile.TemporaryDirectory(prefix="return-check-temp-", dir=parent) as temp:
                target = Path(temp).resolve() / "checker.py"
                target.write_text("pass\n")
                resolved_root = root.resolve()
                self.assertTrue(target.is_relative_to(resolved_root),
                                f"checker must exercise {name}")
                if case_variant:
                    varied_root = resolved_root.with_name(resolved_root.name.swapcase())
                    varied = varied_root / target.relative_to(resolved_root)
                    if not varied.exists():
                        varied.parent.mkdir(parents=True, exist_ok=True)
                        varied.write_text("pass\n")
                        self.addCleanup(shutil.rmtree, varied_root, True)
                    target = varied
                self.env["TMPDIR"] = str(root if name.startswith("TMPDIR") else custom)
                for linked in (False, True):
                    for dry in (False, True):
                        with self.subTest(root=name, linked=linked, dry=dry):
                            path = target
                            if linked:
                                path = self.fixture.root / f"temp-link-{self.fixture.runs}.py"
                                path.symlink_to(target)
                            self.refuse("lane_launch_return_check_unconfined",
                                        "--return-check", str(path), dry=dry)

    def test_unclassifiable_root_is_unconfined(self):
        loop = self.fixture.root / "temp-loop"
        loop.symlink_to(loop)
        self.env["TMPDIR"] = str(loop)
        for dry in (False, True):
            with self.subTest(dry=dry):
                self.refuse("lane_launch_return_check_unconfined",
                            "--return-check", str(self.checker), dry=dry)

    def test_named_checker_arguments_and_failure(self):
        ambient = self.fixture.root / "ambient.py"
        ambient.write_text("raise SystemExit(0)\n")
        self.env["BUILDER_RETURN_CHECK"] = str(ambient)
        result = self.launch("--return-check", str(self.checker))
        self.assertEqual(result.returncode, 79, result.stderr)
        self.assertIn("builder return check failed", result.stderr)
        self.assertIn("named check ran", result.stderr)
        scratch = self.fixture.scratch.resolve()
        self.assertEqual(json.loads(self.log.read_text()), [
            str(self.checker.resolve()), str(self.wt),
            "--handback", str(scratch / "handback/WK1-r1"),
            "--snapshot", str(scratch / ".handback-snapshot-WK1-build-r1.json"),
            "--round-base", self.base, "--base", self.base,
            "--lane-output", str(self.fixture.root / "result.output.md")])
        self.assertTrue((scratch / "spawns.tsv").exists())

    def test_relative_resolved_once(self):
        link = self.fixture.root / "relative.py"
        link.symlink_to(self.checker)
        other = self.fixture.root / "other.py"
        other.write_text("raise SystemExit(0)\n")
        self.fixture._executable("codex", '''#!/bin/sh
case "$*" in
  *lane-probe*) echo probe_exit=1; echo wt_probe_exit=1; echo common_probe_exit=1 ;;
  *) ln -sf "$OTHER_CHECK" "$CHECK_LINK"; cat "$TEST_RETURN" ;;
esac
''')
        self.env.update(OTHER_CHECK=str(other), CHECK_LINK=str(link))
        # The caller cwd is deliberately neither the worktree nor toolkit.
        old = Path.cwd()
        try:
            os.chdir(self.fixture.root)
            dry_result = self.launch("--return-check", "relative.py", dry=True)
            self.assertEqual(dry_result.returncode, 0, dry_result.stderr)
            result = self.launch("--return-check", "relative.py")
        finally:
            os.chdir(old)
        self.assertEqual(result.returncode, 79, result.stderr)
        self.assertEqual(json.loads(self.log.read_text())[0], str(self.checker.resolve()))

    def test_dry_run_never_runs_checker(self):
        result = self.launch("--return-check", str(self.checker), dry=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.log.exists())
        calls = self.fixture.calls.read_text() if self.fixture.calls.exists() else ""
        self.assertNotIn("codex ", calls)
        self.assertNotIn("omp -p", calls)
        self.assertEqual(list(self.fixture.scratch.iterdir()), [])

    def test_no_ambient_source(self):
        launcher = LANE.read_text()
        self.assertNotIn("BUILDER_RETURN_CHECK", launcher)
        self.assertNotIn("builder_return_check.py", launcher)
        self.assertNotIn("packet_writer.py", launcher)
        self.assertNotIn("roll-dispatch.sh", launcher)
        self.assertNotIn("roll-queue.sh", launcher)


class CapacityRetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.wt, self.real_git = linked_worktree(self)
        temp = tempfile.TemporaryDirectory(prefix="capacity-retry-")
        self.addCleanup(temp.cleanup)
        self.fixture = LaneFixture(Path(temp.name))
        self.fixture.catalog.write_text(json.dumps({"models": [
            {"selector": "openai-codex/gpt-5.6-sol", "contextWindow": 1000000},
        ]}), encoding="utf-8")
        self.completed = self.fixture.root / "completed.jsonl"
        self.completed.write_text(
            (FIXTURES / "lane-result-completed.jsonl").read_text(encoding="utf-8")
            .replace('"provider":"xai-oauth","model":"grok-4.6"',
                     '"provider":"openai-codex","model":"gpt-5.6-sol"'),
            encoding="utf-8")
        self.fixture._executable("codex", '''#!/bin/sh
case "$*" in
  *lane-probe*) echo probe_exit=1; echo wt_probe_exit=1; echo common_probe_exit=1; exit 0 ;;
esac
count=0
[ ! -f "$ATTEMPTS" ] || count=$(cat "$ATTEMPTS")
count=$((count + 1))
printf '%s\\n' "$count" > "$ATTEMPTS"
python3 -B - "$count" "$TEST_RETURN" <<'PY'
import os, sys
from pathlib import Path
root = Path(sys.argv[2]).parent
if sys.argv[1] == "2":
    archive = root / "result.events.attempt-1.jsonl"
    if archive.exists() and archive.stat().st_ino == int((root / "writer1").read_text()):
        (root / "rotated-before-write").touch()
(root / ("writer" + sys.argv[1])).write_text(str(os.fstat(1).st_ino))
PY
if [ "$COMMIT_IN_LANE" = 1 ]; then
  "$TEST_REAL_GIT" -C "$TEST_WT" -c user.name=t -c user.email=t@example.invalid commit --allow-empty -m "in-lane commit" || exit 99
fi
if [ "$WRITE_HANDBACK_IN_LANE" = 1 ]; then
  mkdir -p "$TEST_HANDBACK"
  echo "STATUS: BLOCKED" > "$TEST_HANDBACK/handback.md"
fi
  if [ "$VERDICT_BEFORE_CAPACITY" = 1 ]; then
    printf '%s\\n' '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"VERDICT: REQUEST_CHANGES\\nFound 1 bug."}],"provider":"openai-codex","model":"gpt-5.6-sol"}}'
  fi
  if [ "$NARRATION_BEFORE_CAPACITY" = 1 ]; then
    printf '%s\\n' '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"I will analyze the diff and report review findings."}],"provider":"openai-codex","model":"gpt-5.6-sol"}}'
  fi
if [ "$count" -le "$CAPACITY_FAILURES" ]; then
  if [ "$count" -eq 2 ]; then
    echo '{"type":"agent_end","isTerminal":true,"messages":[{"role":"assistant","stopReason":"error","content":[{"type":"text","text":"Selected model is at capacity. Please try a different model."}]}]}'
  else
    echo '{"type":"error","message":"Selected model is at capacity. Please try a different model."}'
    echo '{"type":"turn.failed","error":{"message":"Selected model is at capacity. Please try a different model."}}'
  fi
  exit 75
fi
if [ "$OTHER_FAILURE" = 1 ]; then
  echo '{"type":"session","prompt":"model at capacity"}'
  echo '{"type":"message_end","message":{"content":[{"type":"text","text":"model at capacity"}]}}'
  echo '{"type":"error","error":{"message":"invalid credentials"}}'
  exit 76
fi
if [ "$TURN_FAILED_NONCAP" = 1 ]; then
  echo '{"type":"turn_start"}'
  echo '{"type":"turn.failed","error":{"message":"invalid credentials"}}'
  exit 78
fi
if [ "$DISK_FAILURE" = 1 ]; then
  echo '{"type":"error","message":"disk at capacity"}'
  exit 77
fi
cat "$TEST_RETURN"
''')
        self.fixture._executable("sleep", '#!/bin/sh\nprintf "%s\\n" "$1" >> "$SLEEPS"\n')
        self.attempts = self.fixture.root / "attempts"
        self.sleeps = self.fixture.root / "sleeps"
        self.fixture._executable("cp", f'''#!/bin/sh
case "$*" in *.events.*) echo "$*" >> "$TEST_RETURN.copies" ;; esac
exec "{shutil.which('cp')}" "$@"
''')

    def assert_streams(self, retry=False):
        root = self.fixture.root
        self.assertFalse(Path(str(self.completed) + ".copies").exists(), "transient stream copy")
        raw = root / "result.events.jsonl"
        expected = [raw]
        if retry:
            self.assertTrue((root / "rotated-before-write").exists(), "first inode missing at retry")
            archive = root / "result.events.attempt-1.jsonl"
            expected.insert(0, archive)
            self.assertEqual(archive.read_bytes(),
                             b'{"type":"error","message":"Selected model is at capacity. Please try a different model."}\n'
                             b'{"type":"turn.failed","error":{"message":"Selected model is at capacity. Please try a different model."}}\n')
        self.assertEqual(set(root.glob("result.events.*")), set(expected))
        self.assertEqual(len({p.stat().st_ino for p in expected}), len(expected))
        for ordinal, path in enumerate(expected, 1):
            self.assertEqual(path.stat().st_nlink, 1)
            self.assertEqual(path.stat().st_ino, int((root / f"writer{ordinal}").read_text()))
        return raw

    def test_one_stream_success(self):
        result, count, _ = self.run_case(0)
        self.assertEqual((result.returncode, count), (0, 1), result.stderr)
        self.assertEqual(self.assert_streams().read_bytes(), self.completed.read_bytes())

    def test_unterminated_combined_failure(self):
        self.fixture._executable("codex", (self.fixture.bin / "codex").read_text().replace(
            'cat "$TEST_RETURN"', "printf stdout; printf stderr >&2; exit 71"))
        result, count, _ = self.run_case(0)
        self.assertEqual((result.returncode, count), (71, 1), result.stderr)
        self.assertEqual(self.assert_streams().read_bytes(), b"stdoutstderr")

    def test_archive_destination_race(self):
        self.fixture._executable("sleep", '''#!/bin/sh
printf racing > "${TEST_RETURN%/*}/result.events.attempt-1.jsonl"
''')
        result, count, _ = self.run_case(1)
        self.assertEqual(count, 1, "archive collision must stop retry")
        self.assertIn("lane_capture_failed", result.stderr)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.fixture.root / "result.events.attempt-1.jsonl").read_bytes(), b"racing")
        self.assertIn(b"turn.failed", (self.fixture.root / "result.events.jsonl").read_bytes())

    def test_interrupted_rotation(self):
        self.fixture._executable("sleep", '#!/bin/sh\nkill -TERM "$PPID"\n')
        result, count, _ = self.run_case(1)
        self.assertEqual((result.returncode, count), (143, 1))
        self.assertIn(b"turn.failed", self.assert_streams().read_bytes())

    def test_writer_replaced_before_read(self):
        self.fixture._executable("codex", (self.fixture.bin / "codex").read_text() + '''
raw="${TEST_RETURN%/*}/result.events.jsonl"
mv "$raw" "$raw.held"
cat "$TEST_RETURN" > "$raw"
''')
        result, count, _ = self.run_case(0)
        self.assertEqual(count, 1)
        self.assertNotEqual(result.returncode, 0, "replacement writer trusted")
        self.assertFalse((self.fixture.root / "result.json").exists())
        self.assertEqual((self.fixture.root / "result.events.jsonl.held").read_bytes(), self.completed.read_bytes())

    def test_result_arrives_during_capture(self):
        self.fixture._executable("codex", (self.fixture.bin / "codex").read_text() + '''
printf competing > "${TEST_RETURN%/*}/result.json"
''')
        result, count, _ = self.run_case(0)
        self.assertEqual(count, 1)
        self.assertNotEqual(result.returncode, 0, "competing result replaced")
        self.assertEqual((self.fixture.root / "result.json").read_bytes(), b"competing")
        self.assertFalse((self.fixture.root / "result.output.md").exists())
        self.assertEqual(self.assert_streams().read_bytes(), self.completed.read_bytes())

    def test_unsafe_raw(self):
        raw = self.fixture.root / "result.events.jsonl"
        data = self.completed.read_bytes()
        for link in (os.symlink, os.link):
            with self.subTest(link=link):
                link(self.completed, raw)
                result, count, _ = self.run_case(0)
                raw.unlink()
                self.assertEqual(count, 0, "unsafe stream launched a writer")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.completed.read_bytes(), data)

    def test_partial_and_legacy_families(self):
        root = self.fixture.root
        old = [root / "result.events.jsonl.attempt-2", root / "result.rerun-1.output.md"]
        for path in old:
            path.write_bytes(b"old")
        result, count, _ = self.run_case(0)
        self.assertEqual((result.returncode, count), (0, 1), result.stderr)
        self.assertIn(f"LANE_RESULT_PATH={root}/result.rerun-2.json\n", result.stdout)
        self.assertEqual([p.read_bytes() for p in old], [b"old", b"old"])
        self.assertIn(str(root / "result.rerun-2.json"), (self.fixture.scratch / "spawns.tsv").read_text())

    def run_case(self, capacity_failures: int, other_failure: bool = False,
                 disk_failure: bool = False, backoff_env: str | None = "0",
                 commit_in_lane: bool = False, write_handback: bool = False,
                 verdict_before_capacity: bool = False,
                 narration_before_capacity: bool = False,
                 turn_failed_noncap: bool = False,
                 result_helper: Path | str | None = None):
        script = Path(os.environ.get("LANE_LAUNCH_SCRIPT", str(LANE)))
        handback_dir = self.fixture.scratch / "handback" / "WK1-r1"
        extra_env = {
            "ATTEMPTS": str(self.attempts),
            "SLEEPS": str(self.sleeps),
            "CAPACITY_FAILURES": str(capacity_failures),
            "OTHER_FAILURE": "1" if other_failure else "0",
            "DISK_FAILURE": "1" if disk_failure else "0",
            "COMMIT_IN_LANE": "1" if commit_in_lane else "0",
            "WRITE_HANDBACK_IN_LANE": "1" if write_handback else "0",
            "VERDICT_BEFORE_CAPACITY": "1" if verdict_before_capacity else "0",
            "NARRATION_BEFORE_CAPACITY": "1" if narration_before_capacity else "0",
            "TURN_FAILED_NONCAP": "1" if turn_failed_noncap else "0",
            "TEST_WT": str(self.wt),
            "TEST_HANDBACK": str(handback_dir),
            "TEST_RETURN": str(self.completed),
            "TEST_REAL_GIT": self.real_git,
        }
        if result_helper is not None:
            extra_env["RESULT_HELPER"] = str(result_helper)
        if backoff_env is not None:
            extra_env["LANE_LAUNCH_CAPACITY_BACKOFF_SECONDS"] = backoff_env
        result = self.fixture.run(
            positionals=[str(self.wt), "openai-codex/gpt-5.6-sol", "medium",
                         str(self.fixture.brief), str(self.fixture.root / "result.json")],
            dry_run=False, script=script,
            extra_env=extra_env)
        count = int(self.attempts.read_text()) if self.attempts.exists() else 0
        delays = self.sleeps.read_text().splitlines() if self.sleeps.exists() else []
        return result, count, delays

    def test_capacity_then_success(self) -> None:
        result, count, delays = self.run_case(1)
        self.assertEqual(count, 2, "one capacity failure must cause one retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(delays, ["0"], "retry must back off")
        self.assertTrue((self.fixture.root / "result.json").is_file())
        spawns = (self.fixture.scratch / "spawns.tsv").read_text()
        self.assertIn("\tretry=1\t", spawns)
        envelope = json.loads((self.fixture.root / "result.json").read_text())
        self.assertEqual(envelope.get("retry"), 1)
        self.assertEqual(self.assert_streams(retry=True).read_bytes(), self.completed.read_bytes())

    def test_terminal_capacity_on_retry_is_exhausted(self) -> None:
        result, count, delays = self.run_case(2)
        self.assertEqual(count, 2, "only one capacity retry is attempted")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn("DEAD after 2 attempts", result.stderr)
        self.assertEqual(delays, ["0"])
        spawns = (self.fixture.scratch / "spawns.tsv").read_text()
        self.assertIn("exit=75", spawns)
        self.assertIn("\tretry=1\t", spawns)
        envelope = json.loads((self.fixture.root / "result.json").read_text())
        self.assertEqual(envelope.get("retry"), 1)
        self.assertEqual(envelope.get("no_retry_reason"), "exhausted")
        self.assertEqual(envelope.get("retry_reason"), "exhausted")
        self.assertEqual(envelope.get("exit_status"), 75)
        self.assertIn(b'"isTerminal":true', self.assert_streams(retry=True).read_bytes())

    def test_narration_text_then_capacity_error_retries(self) -> None:
        result, count, delays = self.run_case(1, narration_before_capacity=True)
        self.assertEqual(count, 2, "assistant narration before capacity failure must still retry")
        self.assertEqual(delays, ["0"], "retry must back off")
        self.assertEqual(result.returncode, 0, result.stderr)
        spawns = (self.fixture.scratch / "spawns.tsv").read_text()
        self.assertIn("\tretry=1\t", spawns)
        envelope = json.loads((self.fixture.root / "result.json").read_text())
        self.assertEqual(envelope.get("retry"), 1)
        self.assertNotIn("no_retry_reason", envelope)

    def test_verdict_text_then_capacity_error_does_not_retry(self) -> None:
        result, count, delays = self.run_case(1, verdict_before_capacity=True)
        self.assertEqual(count, 1, "verdict text before capacity failure must not retry")
        self.assertEqual(delays, [])
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn("lane_launch_capacity_no_retry: substantive output", result.stderr)
        spawns = (self.fixture.scratch / "spawns.tsv").read_text()
        self.assertIn("exit=75", spawns)
        self.assertIn("\tretry=0\t", spawns)
        raw_events = (self.fixture.root / "result.events.jsonl").read_text()
        self.assertIn("VERDICT: REQUEST_CHANGES", raw_events)
        self.assert_streams()
        envelope = json.loads((self.fixture.root / "result.json").read_text())
        self.assertEqual(envelope.get("retry"), 0)
        self.assertEqual(envelope.get("no_retry_reason"), "substantive output")
        self.assertEqual(envelope.get("retry_reason"), "substantive output")
        self.assertEqual(envelope.get("exit_status"), 75)

    def test_no_retry_result_writer_refusal_is_surfaced(self) -> None:
        refuser = self.fixture.scratch / "refusing_result_helper.py"
        refuser.write_text(
            'import sys, runpy\n'
            'if "--no-retry-reason" in sys.argv:\n'
            '    print("lane_return_unverifiable")\n'
            '    sys.exit(85)\n'
            f'runpy.run_path("{ROOT / "scripts" / "lane_result.py"}", run_name="__main__")\n'
        )
        result, count, delays = self.run_case(
            1, verdict_before_capacity=True, result_helper=refuser
        )
        self.assertEqual(count, 1)
        self.assertEqual(result.returncode, 85, result.stderr)
        self.assertIn("lane_return_unverifiable", result.stderr)
        done = self.fixture.root / "WK1-review-r1.done"
        self.assertEqual(done.read_text().splitlines(), ["85", "lane_return_unverifiable"])
        spawns = (self.fixture.scratch / "spawns.tsv").read_text()
        self.assertIn("exit=lane_return_unverifiable", spawns)

    def test_stale_handback_present_before_launch_retries_on_capacity(self) -> None:
        handback_dir = self.fixture.scratch / "handback" / "WK1-r1"
        handback_dir.mkdir(parents=True, exist_ok=True)
        stale = handback_dir / "stale.md"
        stale.write_text("STATUS: DONE\nstale handback from earlier run\n")
        result, count, delays = self.run_case(1)
        self.assertEqual(count, 2, "stale handback must allow capacity retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(delays, ["0"], "retry must back off")
        spawns = (self.fixture.scratch / "spawns.tsv").read_text()
        self.assertIn("\tretry=1\t", spawns)
        envelope = json.loads((self.fixture.root / "result.json").read_text())
        self.assertEqual(envelope.get("retry"), 1)
        self.assertNotIn("no_retry_reason", envelope)

    def test_capacity_exhaustion_reports_failure(self) -> None:
        result, count, delays = self.run_case(2)
        self.assertEqual(count, 2, "capacity failures must stop after one retry")
        self.assertEqual(delays, ["0"], "one retry means one backoff")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn("DEAD after 2 attempts", result.stderr)
        done = self.fixture.root / "WK1-review-r1.done"
        self.assertEqual(done.read_text().strip(), "75")
        spawns = (self.fixture.scratch / "spawns.tsv").read_text()
        self.assertIn("exit=75", spawns)
        self.assertIn("\tretry=1\t", spawns)
        envelope = json.loads((self.fixture.root / "result.json").read_text())
        self.assertEqual(envelope.get("retry"), 1)
        self.assertEqual(envelope.get("no_retry_reason"), "exhausted")
        self.assertEqual(envelope.get("retry_reason"), "exhausted")
        self.assertEqual(envelope.get("exit_status"), 75)
        monitor = subprocess.run(
            ["python3", str(ROOT / "scripts" / "wait-lane"),
             "--scratch", str(self.fixture.scratch),
             "--result", f"WK1:review:r1={self.fixture.root / 'result.json'}",
             "--deadline", "1", "WK1:review:r1"],
            text=True, capture_output=True, check=False)
        self.assertEqual(monitor.returncode, 1, monitor.stdout + monitor.stderr)
        self.assertIn("done exit=75", monitor.stdout)

    def test_committed_capacity_failure_does_not_retry(self) -> None:
        result, count, delays = self.run_case(1, commit_in_lane=True)
        self.assertEqual(count, 1, "committed lane must not retry")
        self.assertEqual(delays, [])
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn("lane_launch_capacity_no_retry: committed", result.stderr)
        self.assert_streams()
        spawns = (self.fixture.scratch / "spawns.tsv").read_text()
        self.assertIn("exit=75", spawns)
        self.assertIn("\tretry=0\t", spawns)
        envelope = json.loads((self.fixture.root / "result.json").read_text())
        self.assertEqual(envelope.get("retry"), 0)
        self.assertEqual(envelope.get("no_retry_reason"), "committed")
        self.assertEqual(envelope.get("retry_reason"), "committed")
        self.assertEqual(envelope.get("exit_status"), 75)

    def test_handback_written_capacity_failure_does_not_retry(self) -> None:
        result, count, delays = self.run_case(1, write_handback=True)
        self.assertEqual(count, 1, "lane that wrote a handback must not retry")
        self.assertEqual(delays, [])
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn("lane_launch_capacity_no_retry: handback", result.stderr)
        self.assert_streams()
        spawns = (self.fixture.scratch / "spawns.tsv").read_text()
        self.assertIn("exit=75", spawns)
        self.assertIn("\tretry=0\t", spawns)
        envelope = json.loads((self.fixture.root / "result.json").read_text())
        self.assertEqual(envelope.get("retry"), 0)
        self.assertEqual(envelope.get("no_retry_reason"), "handback")
        self.assertEqual(envelope.get("retry_reason"), "handback")
        self.assertEqual(envelope.get("exit_status"), 75)

    def test_default_backoff_is_jittered_within_range(self) -> None:
        result, count, delays = self.run_case(1, backoff_env=None)
        self.assertEqual(count, 2, "one capacity failure must cause one retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(delays), 1)
        delay = int(delays[0])
        self.assertGreaterEqual(delay, 60, f"backoff {delay} must be >= 60")
        self.assertLessEqual(delay, 120, f"backoff {delay} must be <= 120")
    def test_other_error_is_not_retried(self) -> None:
        result, count, delays = self.run_case(0, other_failure=True)
        self.assertEqual(count, 1, "earlier capacity text must not retry another error")
        self.assertEqual(delays, [])
        self.assertEqual(result.returncode, 76, result.stderr)
        self.assertIn(b"invalid credentials", self.assert_streams().read_bytes())

    def test_non_capacity_turn_failed_is_not_retried(self) -> None:
        result, count, delays = self.run_case(0, turn_failed_noncap=True)
        self.assertEqual(count, 1, "non-capacity turn.failed must not retry")
        self.assertEqual(delays, [])
        self.assertEqual(result.returncode, 78, result.stderr)

    def test_disk_capacity_error_is_not_retried(self) -> None:
        result, count, delays = self.run_case(0, disk_failure=True)
        self.assertEqual(count, 1, "disk capacity error must not retry")
        self.assertEqual(delays, [])
        self.assertEqual(result.returncode, 77, result.stderr)


class EngineHarnessContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="engine-harness-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config_home = self.root / "config"
        self.env = dict(os.environ, HOME=str(self.root / "home"),
                        XDG_CONFIG_HOME=str(self.config_home),
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        from test_lane_engine_identity import EngineRepo, ENGINE_FIXTURE, POLICY
        self.engine = EngineRepo(
            self.root / "engine", source=(ENGINE_FIXTURE / "engine.py").read_text(),
            manifest=json.loads((ENGINE_FIXTURE / "adapter.json").read_text()),
            policy=POLICY.read_bytes(), config_home=self.config_home)
        install_pool_baseline(self.config_home)
        write_registry_baseline(self.config_home, ())

    def resolve(self, *args, mode=("--engine-harness",)):
        return subprocess.run([sys.executable, "-I", str(WORK_KIND_MODEL), *mode, *args],
                              env=self.env, capture_output=True, text=True, timeout=30)

    def overlay(self, name, document):
        target = self.root / name
        target.write_text(json.dumps(document))
        return str(target)

    def test_shipped_engine_byte_parity(self):
        write_registry_statuses(self.config_home, {
            SOL: {"review": "qualified"},
            "claude-sonnet-5-5": {"review": "qualified"},
            "openai-codex/gpt-5.6-sol": {"review": "failed"},
        })
        claude_only = self.overlay("claude-only.json", {
            "version": 1, "work_kinds": [{"id": "review", "models": ["claude-sonnet-5-5"]}]})
        unqualified = self.overlay("unqualified.json", {
            "version": 1, "work_kinds": [{"id": "review", "models": ["openai-codex/gpt-5.6-sol"]}]})
        broken = self.root / "broken.json"
        broken.write_text("{")
        cases = [
            (["--work-kind", "review"], 0),
            (["--work-kind", "review", "--check-model", SOL], 0),
            (["--work-kind", "review", "--check-model", "openai-codex/gpt-5.6-sol"], 7),
            (["--work-kind", "review", "--check-model", "unknown/model"], 8),
            (["--work-kind", "review", "--config", str(broken)], 3),
            (["--work-kind", "unknown"], 4),
            (["--work-kind", "review", "--config", claude_only], 5),
            (["--work-kind", "review", "--config", unqualified], 7),
        ]
        for args, status in cases:
            with self.subTest(args=args):
                explicit = self.resolve(*args, mode=("--harness", "omp"))
                engine = self.resolve(*args)
                self.assertEqual(explicit.returncode, status, explicit.stderr)
                self.assertEqual((engine.returncode, engine.stdout, engine.stderr),
                                 (explicit.returncode, explicit.stdout, explicit.stderr),
                                 "engine mode must preserve every receipt and refusal byte")

    def test_counterfactual_surface_controls_pick_and_receipt(self):
        from test_lane_engine_identity import FIXTURE_ENGINE
        self.engine.source = FIXTURE_ENGINE
        self.engine.pin()
        config = self.overlay("counterfactual.json", {
            "version": 1,
            "pools": [{"id": "forge-pool", "tier": "secondary", "billing": "quota",
                       "windows": ["unmetered"]}],
            "models": [{"id": "forge::anvil.8", "pool": "forge-pool"}],
            "work_kinds": [{"id": "review", "models": ["forge::anvil.8", "claude-sonnet-5-5"]}]})
        write_registry_baseline(self.config_home, (("forge::anvil.8", "review"),))
        result = self.resolve("--work-kind", "review", "--config", config)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("forge::anvil.8\t"), result.stdout)
        self.assertIn("harness=quartz ", result.stdout)
        explicit = self.resolve("--work-kind", "review", "--config", config,
                                mode=("--harness", "quartz"))
        self.assertEqual(result.stdout, explicit.stdout)

    def test_selection_modes_are_required_and_exclusive(self):
        for mode in [(), ("--engine-harness", "--harness", "omp")]:
            with self.subTest(mode=mode):
                result = self.resolve("--work-kind", "review", mode=mode)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("usage:", result.stderr)

    def test_engine_answers_fail_closed(self):
        original = self.engine.source
        for surface, listed in [("claude", True), ("Upper", True), ("omp_name", True),
                                ("omp space", True), ("omp\n", True), ("missing", False)]:
            with self.subTest(surface=surface, listed=listed):
                self.engine.source = original.replace(
                    '"driving_surface": "omp"', f'"driving_surface": {surface!r}')
                if listed:
                    self.engine.source = self.engine.source.replace(
                        "list(SURFACES)", repr([surface]))
                self.engine.pin()
                result = self.resolve("--work-kind", "review")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("lane_engine_response_invalid", result.stderr)

    def test_no_engine_preserves_earlier_refusals(self):
        self.engine.declaration.unlink()
        result = self.resolve("--work-kind", "review")
        explicit = self.resolve("--work-kind", "review", mode=("--harness", "omp"))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("lane_engine_unconfigured", result.stderr)
        self.assertEqual((result.stdout, result.stderr), (explicit.stdout, explicit.stderr))

    def test_surface_lookup_follows_config_and_eligibility_checks(self):
        log = self.root / "operations"
        self.engine.source = self.engine.source.replace(
            "def call(entry, operation, request):",
            f"def call(entry, operation, request):\n    open({str(log)!r}, 'a').write(operation + '\\n')")
        self.engine.pin()
        broken = self.root / "broken.json"
        broken.write_text("{")
        for args, status in [
            (["--work-kind", "review", "--config", str(broken)], 3),
            (["--work-kind", "unknown"], 4),
        ]:
            with self.subTest(args=args):
                result = self.resolve(*args)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(result.stdout, "")
        self.assertFalse(log.exists(), "no engine operation before configuration and eligibility succeed")

    def test_resolver_validates_helper_answer(self):
        import contextlib
        import io
        from test_lane_engine_identity import load_module
        resolver = load_module(WORK_KIND_MODEL, "_surface_resolver")
        for value in [None, 3, "", "Upper", "quartz\n", "claude"]:
            with self.subTest(value=value), patch.dict(os.environ, self.env):
                with patch.object(resolver._facade(), "driving_surface", return_value=value):
                    stdout, stderr = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                        status = resolver.main(["--work-kind", "review", "--engine-harness"])
                self.assertEqual(status, 2, stderr.getvalue())
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn("lane_engine_response_invalid", stderr.getvalue())

    def test_launcher_engine_refusal_has_no_launch_state(self):
        lane_root = self.root / "lane"
        lane_root.mkdir()
        lane = LaneFixture(lane_root)
        # Keep the shipped adapter/policy but make its declared surface reserved.
        self.engine.source = self.engine.source.replace('"driving_surface": "omp"',
                                                        '"driving_surface": "claude"')
        self.engine.pin()
        result = lane.run("--work-kind", "review", extra_env=self.env)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("lane_engine_response_invalid", result.stderr)
        self.assertIn("lane_launch_work_kind_unresolved", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(lane.scratch.iterdir()), [])
        self.assertFalse(lane.calls.exists())

if __name__ == "__main__":
    unittest.main()
