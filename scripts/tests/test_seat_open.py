"""Offline checks of scripts/seat-open.sh with stubbed git and python helpers."""
from __future__ import annotations

import os
import stat
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(os.environ.get("SEAT_OPEN_SCRIPT", ROOT / "scripts" / "seat-open.sh"))

ROUTING = """## Session seats

**Current state, 2026-10-25:** defaults live in § Per-role seat table. DECOY-CURRENT-STATE

## Per-role seat table

**Current state, 2026-10-25** (owner decision). This block governs.

(1) director seats run claude-opus-5-5.

(2) Claude review lanes default to claude-sonnet-5-5.

(3) Lane tier is picked by the row.

Every id below is cited.

| Role | x |
|---|---|
| Builder | y |

- **Home second-family lane, elected 2026-10-16** (Sol through OMP).
- **Every OMP id above is the lane string**
"""

GIT_STUB = """#!/bin/sh
repo=default
if [ "$1" = "-C" ]; then
  repo=$2
  shift 2
fi
key=$(basename "$repo")
slot=$SEAT_OPEN_GIT_CONTROL/$key
mkdir -p "$slot"
printf '%s\\n' "$*" >> "$SEAT_OPEN_GIT_CONTROL/log"
cmd=$1
[ -n "$cmd" ] || { echo "unexpected git" >&2; exit 90; }
shift
case $cmd in
  fetch)
    rc=0
    [ -f "$slot/fetch.rc" ] && rc=$(cat "$slot/fetch.rc")
    [ -f "$slot/fetch.err" ] && cat "$slot/fetch.err" >&2
    exit "$rc"
    ;;
  diff)
    [ -f "$slot/diff.names" ] && cat "$slot/diff.names"
    rc=0
    [ -f "$slot/diff.rc" ] && rc=$(cat "$slot/diff.rc")
    [ -f "$slot/diff.err" ] && cat "$slot/diff.err" >&2
    exit "$rc"
    ;;
  pull)
    rc=0
    [ -f "$slot/pull.rc" ] && rc=$(cat "$slot/pull.rc")
    [ -f "$slot/pull.err" ] && cat "$slot/pull.err" >&2
    [ -f "$slot/pull.out" ] && cat "$slot/pull.out"
    exit "$rc"
    ;;
  *)
    echo "unexpected git $cmd $*" >&2
    exit 90
    ;;
esac
"""

PY_STUB = """#!/bin/sh
script=
for a in "$@"; do
  case $a in
    *.py) script=$a; break ;;
  esac
done
base=$(basename "$script")
printf 'HARNESS_ROOT=%s\\n' "${HARNESS_ROOT-}" >> "$SEAT_OPEN_PY_CONTROL/env.log"
slot=$SEAT_OPEN_PY_CONTROL/$base
if [ ! -d "$slot" ]; then
  echo "unexpected python $*" >&2
  exit 90
fi
[ -f "$slot/out" ] && cat "$slot/out"
[ -f "$slot/err" ] && cat "$slot/err" >&2
rc=0
[ -f "$slot/rc" ] && rc=$(cat "$slot/rc")
exit "$rc"
"""

OMP_STUB = """#!/bin/sh
echo "unexpected omp $*" >&2
exit 90
"""

SUCCESS_FIELDS = (
    "pull foundry: ok",
    "live-wrappers foundry:",
    "pull toolkit: ok",
    "live-wrappers toolkit:",
    "meters:",
    "model-routing:",
    "Current state",
    "Home second-family lane",
    "prereq_state:",
)


def _chmod_x(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _write_slot(slot: Path, *, rc: int = 0, out: str = "", err: str = "") -> None:
    slot.mkdir(parents=True, exist_ok=True)
    (slot / "rc").write_text(str(rc), encoding="utf-8")
    (slot / "out").write_text(out, encoding="utf-8")
    (slot / "err").write_text(err, encoding="utf-8")


def setup(tmp_path: Path) -> dict[str, Path]:
    home = tmp_path / "home"
    home.mkdir()
    foundry = tmp_path / "foundry"
    toolkit = tmp_path / "toolkit"
    (foundry / "standards").mkdir(parents=True)
    (toolkit / "scripts" / "lanes").mkdir(parents=True)
    (toolkit / "skills" / "orchestrate").mkdir(parents=True)
    (toolkit / "scripts" / "lanes" / "meter_board.py").write_text("# stub\n", encoding="utf-8")
    (toolkit / "skills" / "orchestrate" / "managed_hook_prereq.py").write_text("# stub\n", encoding="utf-8")
    (foundry / "standards" / "model-routing.md").write_text(ROUTING, encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    control = tmp_path / "control"
    git_control = control / "git"
    py_control = control / "py"
    git_control.mkdir(parents=True)
    py_control.mkdir(parents=True)
    git = bindir / "git"
    git.write_text(GIT_STUB, encoding="utf-8")
    _chmod_x(git)
    python3 = bindir / "python3"
    python3.write_text(PY_STUB, encoding="utf-8")
    _chmod_x(python3)
    omp = bindir / "omp"
    omp.write_text(OMP_STUB, encoding="utf-8")
    _chmod_x(omp)
    for name in ("foundry", "toolkit"):
        slot = git_control / name
        slot.mkdir()
        (slot / "diff.names").write_text("", encoding="utf-8")
    _write_slot(
        py_control / "meter_board.py",
        out="Claude plan meter: 40% (resets 2026-10-31)\nsecondary usage pools: not sampled for this print\n",
    )
    _write_slot(
        py_control / "managed_hook_prereq.py",
        out="prereq_state: installed=y elected=y attended_override=none unattended=ready\nmanaged_hook_ready\n",
    )
    return {
        "home": home,
        "foundry": foundry,
        "toolkit": toolkit,
        "bindir": bindir,
        "git_control": git_control,
        "py_control": py_control,
    }


def run_open(
    ctx: dict[str, Path],
    extra: list[str] | None = None,
    *,
    script: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("HARNESS_ROOT", None)
    env["HOME"] = str(ctx["home"])
    env["PATH"] = f"{ctx['bindir']}{os.pathsep}{env.get('PATH', '')}"
    env["SEAT_OPEN_GIT_CONTROL"] = str(ctx["git_control"])
    env["SEAT_OPEN_PY_CONTROL"] = str(ctx["py_control"])
    cmd = [
        "bash",
        str(script or SCRIPT),
        "--foundry",
        str(ctx["foundry"]),
        "--toolkit",
        str(ctx["toolkit"]),
        *(extra or []),
    ]
    return subprocess.run(cmd, text=True, capture_output=True, env=env, timeout=15)


def test_success_prints_every_field(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    (ctx["git_control"] / "foundry" / "diff.names").write_text(
        "roadmaps/wave.md\nlaunchd-kit/lib.sh\njobs/x.plist\nREADME.md\n",
        encoding="utf-8",
    )
    result = run_open(ctx)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    for field in SUCCESS_FIELDS:
        assert field in out, f"missing {field!r} in {out!r}"
    assert "launchd-kit/lib.sh" in out
    assert "jobs/x.plist" in out
    assert "roadmaps/wave.md" not in out.split("live-wrappers foundry:", 1)[1].splitlines()[0]
    log = (ctx["git_control"] / "log").read_text(encoding="utf-8")
    assert "pull --ff-only" in log
    assert "diff --name-only HEAD..@{upstream}" in log


def test_failed_pull_is_named_and_nonzero(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    (ctx["git_control"] / "foundry" / "pull.rc").write_text("1", encoding="utf-8")
    (ctx["git_control"] / "foundry" / "pull.err").write_text(
        "fatal: Not possible to fast-forward, aborting.\n",
        encoding="utf-8",
    )
    result = run_open(ctx)
    assert result.returncode != 0, result.stdout
    assert (
        "pull foundry: fail exit=1: fatal: Not possible to fast-forward, aborting."
        in result.stdout
    ), result.stdout
    assert "meters:" in result.stdout
    assert "prereq_state:" in result.stdout
    assert "pull toolkit: ok" in result.stdout


def test_failed_meter_is_named_and_nonzero(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    _write_slot(
        ctx["py_control"] / "meter_board.py",
        rc=1,
        err="usage timeout\n",
    )
    result = run_open(ctx)
    assert result.returncode != 0, result.stdout
    assert "meters: fail exit=1: usage timeout" in result.stdout, result.stdout
    assert "pull foundry: ok" in result.stdout
    assert "prereq_state:" in result.stdout
    assert "model-routing:" in result.stdout


def test_missing_model_routing_is_named_and_nonzero(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    (ctx["foundry"] / "standards" / "model-routing.md").unlink()
    result = run_open(ctx)
    assert result.returncode != 0, result.stdout
    assert "model-routing: fail exit=2: missing file:" in result.stdout, result.stdout
    assert "meters:" in result.stdout
    assert "prereq_state:" in result.stdout


def test_managed_hook_prints_prereq_state_on_refuse(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    _write_slot(
        ctx["py_control"] / "managed_hook_prereq.py",
        rc=2,
        out=(
            "prereq_state: installed=n elected=n "
            "attended_override=none unattended=refused:x\n"
        ),
        err="refuse_builder_spawn: managed_hook_unwired\n",
    )
    result = run_open(ctx)
    assert result.returncode != 0, result.stdout
    assert (
        "prereq_state: installed=n elected=n "
        "attended_override=none unattended=refused:x"
        in result.stdout
    ), result.stdout
    assert (
        "managed-hook: fail exit=2: refuse_builder_spawn: managed_hook_unwired"
        in result.stdout
    ), result.stdout


def test_pull_failure_and_missing_prereq_state_both_named(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    (ctx["git_control"] / "foundry" / "pull.rc").write_text("1", encoding="utf-8")
    (ctx["git_control"] / "foundry" / "pull.err").write_text(
        "fatal: Not possible to fast-forward, aborting.\n",
        encoding="utf-8",
    )
    _write_slot(
        ctx["py_control"] / "managed_hook_prereq.py",
        rc=0,
        out="managed_hook_ready\n",
    )
    result = run_open(ctx)
    assert result.returncode != 0, result.stdout
    assert (
        "pull foundry: fail exit=1: fatal: Not possible to fast-forward, aborting."
        in result.stdout
    ), result.stdout
    assert (
        "managed-hook: fail exit=1: prereq_state line missing" in result.stdout
    ), result.stdout


def test_helper_exit_0_without_prereq_state_is_named(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    _write_slot(
        ctx["py_control"] / "managed_hook_prereq.py",
        rc=0,
        out="managed_hook_ready\n",
    )
    result = run_open(ctx)
    assert result.returncode != 0, result.stdout
    assert (
        "managed-hook: fail exit=1: prereq_state line missing" in result.stdout
    ), result.stdout


def test_model_routing_missing_markers_is_named(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    (ctx["foundry"] / "standards" / "model-routing.md").write_text(
        "## Per-role seat table\n\nNo markers here.\n",
        encoding="utf-8",
    )
    result = run_open(ctx)
    assert result.returncode != 0, result.stdout
    assert (
        "model-routing: fail exit=1: Current state or Home second-family lane missing"
        in result.stdout
    ), result.stdout


def test_model_routing_uses_per_role_current_state_not_decoy(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    result = run_open(ctx)
    assert result.returncode == 0, result.stdout
    assert "This block governs." in result.stdout
    assert "(1) director seats run claude-opus-5-5." in result.stdout
    assert "DECOY-CURRENT-STATE" not in result.stdout


def test_model_routing_current_state_only_outside_section_is_named(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    (ctx["foundry"] / "standards" / "model-routing.md").write_text(
        "## Session seats\n\n"
        "**Current state, 2026-10-25:** DECOY-ONLY-OUTSIDE live in § Per-role seat table.\n\n"
        "## Per-role seat table\n\n"
        "No current-state here.\n\n"
        "- **Home second-family lane, elected 2026-10-16** (Sol through OMP).\n",
        encoding="utf-8",
    )
    result = run_open(ctx)
    assert result.returncode != 0, result.stdout
    assert (
        "model-routing: fail exit=1: Current state or Home second-family lane missing"
        in result.stdout
    ), result.stdout


def test_foundry_flag_exports_harness_root(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    result = run_open(ctx)
    assert result.returncode == 0, result.stdout + result.stderr
    envlog = (ctx["py_control"] / "env.log").read_text(encoding="utf-8")
    foundry = ctx["foundry"]
    logged = [
        line.split("=", 1)[1]
        for line in envlog.splitlines()
        if line.startswith("HARNESS_ROOT=")
    ]
    assert logged, envlog
    for root in logged:
        path = Path(root)
        assert path == foundry or path.resolve() == foundry.resolve(), envlog


def test_no_sot_preserves_output_order_without_merge_probe(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    result = run_open(ctx)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "merge-probe:" not in result.stdout, "unexpected merge-probe output"
    assert result.stderr == ""
    assert result.stdout.splitlines() == [
        "seat-open",
        "live-wrappers foundry: none",
        "pull foundry: ok",
        "live-wrappers toolkit: none",
        "pull toolkit: ok",
        "meters:",
        "Claude plan meter: 40% (resets 2026-10-31)",
        "secondary usage pools: not sampled for this print",
        "model-routing:",
        "**Current state, 2026-10-25** (owner decision). This block governs.",
        "",
        "(1) director seats run claude-opus-5-5.",
        "",
        "(2) Claude review lanes default to claude-sonnet-5-5.",
        "",
        "(3) Lane tier is picked by the row.",
        "",
        "- **Home second-family lane, elected 2026-10-16** (Sol through OMP).",
        "prereq_state: installed=y elected=y attended_override=none unattended=ready",
        "managed_hook_ready",
    ]


def test_sot_is_unknown_before_checks(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    result = run_open(ctx, extra=["--sot", "x"])
    assert result.returncode == 2, "removed --sot must take the usage path"
    assert result.stderr == (
        "usage: seat-open.sh [--foundry DIR] [--toolkit DIR] "
        "[--harness claude|omp]\n"
    )
    assert result.stdout == "", "unknown options must run no checks"
    assert not (ctx["git_control"] / "log").exists()
    assert not (ctx["py_control"] / "env.log").exists()


def test_queue_is_unknown_before_checks(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    result = run_open(ctx, extra=["--queue", "Q"])
    assert result.returncode == 2, "removed --queue must take the usage path"
    assert "usage: seat-open.sh" in result.stderr
    assert result.stdout == "", "unknown options must run no checks"
    assert not (ctx["git_control"] / "log").exists()
    assert not (ctx["py_control"] / "env.log").exists()


def test_omp_names_why_running_argv_json_absent(tmp_path: Path) -> None:
    ctx = setup(tmp_path)
    result = run_open(ctx, extra=["--harness", "omp"])
    assert result.returncode != 0, result.stdout
    assert (
        "managed-hook: fail exit=2: OMP preflight has no live --running-argv-json"
        in result.stdout
    ), result.stdout
