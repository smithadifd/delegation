"""Real shell measurements, including denial adapters and cleanup evidence."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "envelope_preflight.py"
PROBES = ("worktree_write", "common_dir_write", "process_inspect", "scratch_write")


@pytest.fixture(autouse=True)
def process_fixture(tmp_path, monkeypatch):
    # The test runner can itself deny real process tables. Supply the positive
    # command fixture explicitly; live runs still measure the actual ps binary.
    bindir = tmp_path / "bin"
    bindir.mkdir()
    ps = bindir / "ps"
    ps.write_text('#!/bin/sh\n[ "$1" = -p ] && [ "$3" = -o ] && [ "$4" = pid= ] || exit 2\nprintf "%s\\n" "$2"\n')
    ps.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ["PATH"])


@pytest.fixture
def roots(tmp_path):
    worktree = tmp_path / "work tree 'quoted'"
    worktree.mkdir()
    subprocess.run(["git", "init", str(worktree)], check=True, capture_output=True)
    scratch = tmp_path / "scratch 'quoted'"
    scratch.mkdir()
    (scratch / "keep").write_text("owner data")
    return worktree, worktree / ".git", scratch


def run(roots, *options):
    worktree, common, scratch = roots
    before = {root: sorted(str(p.relative_to(root)) for p in root.rglob("*"))
              for root in roots}
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--worktree", str(worktree),
         "--scratch", str(scratch), "--json", "--render-brief", *options],
        capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    for root in roots:
        assert sorted(str(p.relative_to(root)) for p in root.rglob("*")) == before[root]
    assert (scratch / "keep").read_text() == "owner data"
    return result


def payload(result):
    assert result.stdout.startswith("envelope: ")
    return json.loads(result.stdout.splitlines()[1])


@pytest.mark.parametrize("options", [("--command-template", "sh -c {command}"),
                                     ("--harness", "sh")])
def test_all_yes_and_json(roots, options):
    result = run(roots, *options)
    assert result.returncode == 0, result.stderr
    data = payload(result)
    assert {data[name] for name in PROBES} == {"yes"}
    assert set(data) == {*PROBES, "template", "worktree", "common_dir", "checked_at"}
    assert data["worktree"] == str(roots[0].resolve())
    assert data["common_dir"] == str(roots[1].resolve())
    assert data["template"] == "sh -c {command}"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", data["checked_at"])
    assert "## Envelope (measured)\n\nAll four capabilities are available: worktree writes, git common-directory writes, process inspection, and scratch writes." in result.stdout


@pytest.mark.parametrize("probe,sentence", [
    ("common_dir_write", "Commit is refused by this envelope: leave your changes staged with `git add` and say so in the hand-back; the driver commits."),
    ("process_inspect", "Process tables are unavailable here: do not assert on `ps`/`pgrep`; report a missing process check as an envelope fact, not a defect."),
    ("worktree_write", "This envelope cannot build; stop and report the envelope line."),
    ("scratch_write", "Write scratch files only under the worktree."),
])
def test_denial_brief_and_cleanup(roots, tmp_path, probe, sentence):
    # Shell case matches the literal path after confinement_probe-style quoting.
    needle = {"common_dir_write": shlex.quote(str(roots[1].resolve())),
              "worktree_write": shlex.quote(str(roots[0].resolve())) + "/.envelope",
              "scratch_write": shlex.quote(str(roots[2].resolve())),
              "process_inspect": "ps -p"}[probe]
    wrapper = tmp_path / "deny.sh"
    wrapper.write_text(f'#!/bin/sh\ncase "$1" in *{shlex.quote(needle)}*) exit 1;; esac\nexec sh -c "$1"\n')
    result = run(roots, "--command-template", f"sh {shlex.quote(str(wrapper))} {{command}}")
    assert result.returncode == 0, result.stderr
    data = payload(result)
    assert data[probe] == "no"
    assert all(data[name] == "yes" for name in PROBES if name != probe)
    assert sentence in result.stdout


@pytest.mark.parametrize("template", ["sh -c", "", "sh -c {command} {command}"])
def test_bad_template(roots, template):
    result = run(roots, "--command-template", template)
    assert result.returncode == 2
    assert "envelope_preflight_worktree_write" in result.stderr
    assert "exactly one {command}" in result.stderr


@pytest.mark.parametrize("template", ["true {command}", "absent-envelope-executable {command}"])
def test_errors_are_not_denials(roots, template):
    result = run(roots, "--command-template", template)
    assert result.returncode == 2
    assert {payload(result)[name] for name in PROBES} == {"error"}
    assert all(f"envelope_preflight_{name}" in result.stderr for name in PROBES)


def test_child_tmpdir_is_measured(roots):
    worktree, common, scratch = roots
    # Apple's git launcher may create xcrun_db on its first use of TMPDIR.
    # Warm that external tool before measuring our probe's directory changes.
    subprocess.run(["git", "--version"], capture_output=True, check=True,
                   env={**os.environ, "TMPDIR": str(scratch)})
    before = sorted(scratch.iterdir())
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--worktree", str(worktree),
         "--harness", "sh", "--json"], capture_output=True, text=True,
        env={**os.environ, "TMPDIR": str(scratch)},
    )
    assert result.returncode == 0
    assert payload(result)["scratch_write"] == "yes"
    assert sorted(scratch.iterdir()) == before


def test_missing_scratch_directory_is_refused_before_probing(roots, tmp_path):
    worktree, _, _ = roots
    missing = tmp_path / "no such scratch"
    completed = subprocess.run([sys.executable, str(SCRIPT), "--worktree", str(worktree), "--harness", "sh",
                                "--scratch", str(missing)], capture_output=True, text=True)
    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr.startswith("envelope_preflight_scratch_write: --scratch is not a directory: ")
    assert str(missing) in completed.stderr
    assert not missing.exists()


@pytest.mark.parametrize("template,status", [
    ("sh -c 'exit 125' {command}", 125),
    ("sh -c 'kill -KILL $$' {command}", -9),
])
def test_cleanup_or_signal_result_is_an_error(roots, template, status):
    result = run(roots, "--command-template", template)
    assert result.returncode == 2
    assert {payload(result)[name] for name in PROBES} == {"error"}
    assert all(f"envelope_preflight_{name}: cleanup or signal failure ({status})" in result.stderr
               for name in PROBES)


@pytest.mark.parametrize("harness", ["omp", "codex", "claude", "SH", "sh ", ""])
def test_other_harness_values_are_refused_without_a_process(roots, tmp_path, harness):
    # Logging shims stand in front of every launcher a probe or discovery step
    # could start. The sh run is the control that proves they record. The two
    # runtime shims only record: a real one may search PATH and find the shim.
    shims = tmp_path / "shims"
    shims.mkdir()
    for name in ("sh", "bash", "git", "mktemp", "codex", "sandbox-exec"):
        then = "exit 1"
        if name not in ("codex", "sandbox-exec"):
            then = f'exec {shlex.quote(shutil.which(name))} "$@"'
        shim = shims / name
        shim.write_text(f'#!/bin/sh\necho {name} >> "$SHIM_LOG"\n{then}\n')
        shim.chmod(0o755)

    def preflight(value, log):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--worktree", str(roots[0]),
             "--scratch", str(roots[2]), "--harness", value],
            capture_output=True, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "SHIM_LOG": str(log),
                 "PATH": str(shims) + os.pathsep + os.environ["PATH"]},
        )

    control = preflight("sh", tmp_path / "control.log")
    assert control.returncode == 0, control.stderr
    assert {"git", "sh"} <= set((tmp_path / "control.log").read_text().split())
    refused = preflight(harness, tmp_path / "refused.log")
    assert refused.returncode == 2
    assert refused.stdout == ""
    assert f"argument --harness: invalid choice: {harness!r}" in refused.stderr
    assert not (tmp_path / "refused.log").exists()


@pytest.mark.parametrize("harness", ["omp", "codex", "claude", None])
def test_resolver_refuses_other_harness_values(monkeypatch, harness):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    module = importlib.import_module("envelope_preflight")
    with pytest.raises(ValueError, match="unsupported harness"):
        module._resolve_template(harness, None)


@pytest.mark.parametrize("marker,expected", [("present", "yes"), (None, "no")])
def test_caller_environment_reaches_the_probe(roots, tmp_path, monkeypatch, marker, expected):
    monkeypatch.delenv("ENVELOPE_TEST_MARKER", raising=False)
    if marker is not None:
        monkeypatch.setenv("ENVELOPE_TEST_MARKER", marker)
    wrapper = tmp_path / "needs-marker.sh"
    wrapper.write_text('#!/bin/sh\n[ "${ENVELOPE_TEST_MARKER:-}" = present ] || exit 1\nexec sh -c "$1"\n')
    result = run(roots, "--command-template", f"sh {shlex.quote(str(wrapper))} {{command}}")
    assert result.returncode == 0, result.stderr
    assert {payload(result)[name] for name in PROBES} == {expected}
