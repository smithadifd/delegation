"""Toolkit callers of worktree-sweep.py.

Launcher and roll-land cases stay here; worktree-sweep.py's standalone cases
travel with the core in test_worktree_sweep.py.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

import shlex

import pytest

from test_worktree_sweep import (
    cleanup_case, invoke, pushed, register, run_git, run_transfer,
    seat_registry_file, transferred_rows,
)
ROOT = Path(__file__).resolve().parents[2]
HEADER = "repo\tpath\tkind\tseat\trow\tcreated_at"


def test_roll_land_runs_the_row_plan_after_confirmed_merge(tmp_path: Path):
    toolkit = tmp_path / "toolkit"
    scripts = toolkit / "scripts"
    session = toolkit / "skills" / "session-handoff"
    lib = scripts / "lib"
    scripts.mkdir(parents=True)
    session.mkdir(parents=True)
    lib.mkdir()
    shutil.copy2(ROOT / "scripts" / "roll-land.sh", scripts / "roll-land.sh")
    shutil.copy2(ROOT / "scripts" / "lib" / "bounded-run.py", lib / "bounded-run.py")
    (session / "row_state_writeback.py").write_text("import sys\nraise SystemExit(0)\n", encoding="utf-8")
    sweep_log = tmp_path / "sweep.json"
    (scripts / "worktree-sweep.py").write_text(
        "import json, os, pathlib, sys\n"
        "pathlib.Path(os.environ['SWEEP_LOG']).write_text(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/sh\nprintf '%s\\n' '{\"mergedAt\":\"2026-10-29T00:00:00Z\",\"mergeCommit\":{\"oid\":\"abcdef1\"},\"headRefOid\":\"1234567\"}'\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    scratch = tmp_path / "scratch"
    job = scratch / "ROW"
    job.mkdir(parents=True)
    (job / "pr-number.txt").write_text("42\n", encoding="utf-8")
    registry = tmp_path / "cleanup-items.tsv"
    registry.write_text(HEADER + "\n", encoding="utf-8")
    packet = tmp_path / "packet.txt"
    packet.write_text("packet\n", encoding="utf-8")
    sot = tmp_path / "sot.md"
    sot.write_text("sot\n", encoding="utf-8")
    env = os.environ.copy()
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        CLEANUP_ITEMS_REGISTRY=str(registry),
        SWEEP_LOG=str(sweep_log),
    )
    result = subprocess.run(
        [
            str(scripts / "roll-land.sh"), "--confirm-merge", "--scratch", str(scratch),
            "--repo", "owner/repo", "--sot", str(sot), "--packet", str(packet), "ROW",
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(sweep_log.read_text(encoding="utf-8")) == [
        "plan", "--registry", str(registry), "--row", "ROW",
        "--cleanup-log", str(scratch / "cleanup.log"),
    ]


@pytest.fixture
def retiring_case(cleanup_case):
    """A quiet, exited seat; every registry, process fake and git tree is scratch."""
    case = cleanup_case
    pushed(case)
    scratch = case["tmp"].resolve()
    caller_scratch = scratch / "caller"
    caller_scratch.mkdir()
    caller = seat_registry_file(caller_scratch, "caller")
    assert register(case).returncode == 0
    transcript = scratch / "transcript.jsonl"
    transcript.write_text(
        '{"type":"assistant","message":{"role":"assistant","usage":{"input_tokens":1000}}}\n'
    )
    os.utime(transcript, (1, 1))
    info = transcript.stat()
    stamp = "2026-01-01T00:00:00Z"
    session = "12345678-1234-4abc-8def-123456789abc"
    workspace = "00000000-0000-4000-8000-000000000501"
    (scratch / "launch-ledger.tsv").write_text("\t".join((
        stamp, "ROLL", "claude", "model/test", "high", str(case["repo"]),
        "brief", "workspace:501", "7001", "launched", "-",
    )) + "\n")
    (scratch / "seat-lifecycle.tsv").write_text(
        "\t".join((stamp, "launch", "seat", "claude", str(case["repo"]),
                   "workspace:501", "-", "7001", "workspace", "-", workspace, "-", "-")) + "\n"
        + "\t".join((stamp, "watch", "seat", "claude", str(case["repo"]),
                     "-", session, "999999", str(case["registry"].parent),
                     "-", "-", str(info.st_dev), str(info.st_ino))) + "\n"
    )
    (case["registry"].parent / "done.txt").write_text("DONE\n")
    ps = scratch / "gone-ps"
    ps.write_text("#!/bin/sh\nexit 1\n")
    ps.chmod(0o755)
    cmux = scratch / "cmux"
    cmux.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f"  *'--id-format both workspace list'*) echo 'workspace:501 {workspace} seat' ;;\n"
        "  'workspace list') echo 'workspace:501 seat' ;;\n"
        "esac\n"
    )
    cmux.chmod(0o755)
    home = scratch / "home"
    home.mkdir()
    env = case["env"] | {
        "HOME": str(home), "CLEANUP_SEAT": "caller",
        "CLEANUP_ITEMS_REGISTRY": str(caller), "LAUNCH_SEAT_PS": str(ps),
        "CLAUDE_TRANSCRIPT_PATH": str(transcript),
    }
    # Always use the portable fixture guard, including in mutation copies.
    guard = str(case["guard"])
    identity_log = scratch / "guard-identities"
    wrapper = scratch / "guard-wrapper"
    wrapper.write_text(
        "#!/bin/sh\n"
        'printf "%s\\t%s\\n" "$CLEANUP_SEAT" "$CLEANUP_ITEMS_REGISTRY" >>'
        f"{shlex.quote(str(identity_log))}\nexec {shlex.quote(guard)} \"$@\"\n"
    )
    wrapper.chmod(0o755)
    env["CLEANUP_GUARD"] = str(wrapper)
    case.update(caller=caller, caller_scratch=caller_scratch, retire_env=env,
                cmux=cmux, identity_log=identity_log, policy=guard)
    return case


def retire(case, *args):
    return subprocess.run(
        [str(ROOT / "scripts" / "launch-seat.sh"), "retire", "seat",
         "--scratch", str(case["tmp"].resolve()), "--cmux", str(case["cmux"]), *args],
        env=case["retire_env"], text=True, capture_output=True, timeout=30,
    )


def removal_verdict(case, command):
    result = subprocess.run(
        [case["policy"], "--policy"],
        input=json.dumps({"command": command, "cwd": str(case["repo"])}),
        env=case["retire_env"], text=True, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("mode", ["no-successor", "later-launch", "never-armed"])
def test_retire_transfers_and_prints_a_caller_guarded_removal(retiring_case, mode):
    case = retiring_case
    lifecycle = case["tmp"] / "seat-lifecycle.tsv"
    args = []
    if mode == "no-successor":
        args = ["--no-successor"]
    elif mode == "never-armed":
        lifecycle.write_text(lifecycle.read_text().splitlines()[0] + "\n")
        case["cmux"].write_text("#!/bin/sh\necho 'workspace:999 other'\n")
    else:
        with (case["tmp"] / "launch-ledger.tsv").open("a") as stream:
            stream.write("\t".join((
                "2026-01-02T00:00:00Z", "ROLL", "claude", "model/test", "high",
                str(case["repo"]), "brief", "workspace:502", "7002", "launched", "-",
            )) + "\n")
    before = case["registry"].read_bytes()
    result = retire(case, *args)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = [line for line in result.stdout.splitlines() if line.startswith("git ")]
    assert len(commands) == 1, result.stdout + result.stderr
    verdict = removal_verdict(case, commands[0])
    assert verdict == {"decision": "allow", "reason": "accepted"}, verdict
    assert [item[:5] for item in transferred_rows(case["caller"])] == [[
        str(case["repo"]), str(case["worktree"]), "worktree", "caller", "ROW",
    ]], "retire must transfer ownership even when a guard has broader fallbacks"
    assert case["identity_log"].read_text().splitlines() == [
        f"caller\t{case['caller']}"
    ], "retire must plan under the caller identity, not the retired identity"
    assert case["registry"].read_bytes() == before


@pytest.mark.parametrize("already_carried", [False, True])
def test_retire_plans_only_carried_paths(retiring_case, already_carried):
    case = retiring_case
    unrelated = case["tmp"] / "unrelated"
    run_git(case["repo"], "worktree", "add", "-q", "-b", "unrelated",
            str(unrelated), "origin/main")
    gone = case["tmp"] / "gone"
    stamp = "2026-01-01T00:00:00Z"
    with case["caller"].open("a") as stream:
        for path, row in [(unrelated, "OWN"), (gone, "OLD")]:
            stream.write("\t".join((
                str(case["repo"]), str(path), "worktree", "caller", row, stamp,
            )) + "\n")
    if already_carried:
        transferred = run_transfer(
            case["tmp"].resolve(), pred="seat", succ="caller",
            successor_scratch=case["caller_scratch"], env=case["env"],
        )
        assert transferred.returncode == 0, transferred.stderr

    result = retire(case, "--no-successor")

    assert result.returncode == 0, result.stderr
    plans = [line for line in result.stdout.splitlines()
             if line.startswith(("git ", "gone ", "kept "))]
    assert plans == [
        f"git -C {case['repo']} worktree remove {case['worktree']}"
    ], "retire must plan only carried paths, not unrelated or gone caller rows"
    assert removal_verdict(case, plans[0]) == {"decision": "allow", "reason": "accepted"}


def test_retire_with_no_carried_paths_does_not_plan_caller_rows(retiring_case):
    case = retiring_case
    # The retired seat holds no worktree row, so transfer carries nothing
    # (it carries every row the seat holds, wherever its path lies).
    case["registry"].write_text(HEADER + "\n")
    with case["caller"].open("a") as stream:
        stream.write("\t".join((
            str(case["repo"]), str(case["worktree"]), "worktree", "caller", "OWN",
            "2026-01-01T00:00:00Z",
        )) + "\n")

    result = retire(case, "--no-successor")

    assert result.returncode == 0, result.stderr
    assert "cleanup_transfer: 0 rows from seat to caller" in result.stdout.splitlines()
    assert not any(line.startswith(("git ", "gone ", "kept "))
                   for line in result.stdout.splitlines()), result.stdout


@pytest.mark.parametrize("state,reason", [
    ("unpushed", "unpushed commits"), ("open-pr", "open PR #42"),
])
def test_retire_keeps_clean_unpushed_or_open_pr_worktree(retiring_case, state, reason):
    case = retiring_case
    if state == "unpushed":
        (case["worktree"] / "feature.txt").write_text("new commit\n")
        run_git(case["worktree"], "commit", "-qam", "unpushed")
    else:
        case["retire_env"]["GH_OPEN"] = "42"

    result = retire(case, "--no-successor")

    assert result.returncode == 0, result.stderr
    assert f"kept {case['worktree']}: {reason}" in result.stdout, result.stdout
    assert not any(line.startswith("git ") for line in result.stdout.splitlines())
    # These are plan decisions, not guard refusals for registered clean trees.
    assert removal_verdict(
        case, f"git -C {case['repo']} worktree remove {case['worktree']}"
    ) == {"decision": "allow", "reason": "accepted"}


def test_retire_keeps_dirty_worktree_and_caller_guard_denies(retiring_case):
    case = retiring_case
    (case["worktree"] / "feature.txt").write_text("uncommitted\n")
    result = retire(case, "--no-successor")
    assert result.returncode == 0, result.stderr
    assert f"kept {case['worktree']}:" in result.stdout, result.stdout
    assert not any(line.startswith("git ") for line in result.stdout.splitlines())
    verdict = removal_verdict(
        case, f"git -C {case['repo']} worktree remove {case['worktree']}"
    )
    assert verdict == {"decision": "deny", "reason": "unsafe_worktree_remove"}
    assert transferred_rows(case["caller"])[0][3] == "caller"


@pytest.mark.parametrize("form", [
    "wrong-label", "wrong-basename", "relative", "dotdot", "symlink",
    "unset-registry", "unset-seat", "same-seat", "dash-path", "help", "dash-n",
    "double-dash", "dash-seat",
])
def test_retire_refuses_non_rebuilding_caller_registry(retiring_case, form):
    case = retiring_case
    env = case["retire_env"]
    caller = str(case["caller"])
    if form == "wrong-label":
        env["CLEANUP_ITEMS_REGISTRY"] = caller.replace("watch-caller", "watch-other")
    elif form == "wrong-basename":
        env["CLEANUP_ITEMS_REGISTRY"] = caller.replace("cleanup-items.tsv", "other.tsv")
    elif form == "relative":
        env["CLEANUP_ITEMS_REGISTRY"] = os.path.relpath(caller)
    elif form == "dotdot":
        env["CLEANUP_ITEMS_REGISTRY"] = str(case["caller_scratch"]) + "/../caller/watch-caller/cleanup-items.tsv"
    elif form == "symlink":
        link = case["tmp"] / "caller-link"
        link.symlink_to(case["caller_scratch"], target_is_directory=True)
        env["CLEANUP_ITEMS_REGISTRY"] = str(link / "watch-caller" / "cleanup-items.tsv")
    elif form == "unset-registry":
        env.pop("CLEANUP_ITEMS_REGISTRY")
    elif form == "unset-seat":
        env.pop("CLEANUP_SEAT")
    elif form in ("dash-path", "help", "dash-n", "double-dash"):
        env["CLEANUP_ITEMS_REGISTRY"] = {
            "dash-path": "-x/watch-caller/cleanup-items.tsv",
            "help": "--help", "dash-n": "-n", "double-dash": "--",
        }[form]
    elif form == "dash-seat":
        env["CLEANUP_SEAT"] = "-caller"
    else:
        env["CLEANUP_SEAT"] = "seat"
        env["CLEANUP_ITEMS_REGISTRY"] = str(case["registry"])
    before = case["registry"].read_bytes(), case["caller"].read_bytes()
    result = retire(case, "--no-successor")
    assert result.returncode == 0, result.stderr
    reasons = {
        "unset-seat": "CLEANUP_SEAT is unset",
        "unset-registry": "CLEANUP_ITEMS_REGISTRY is unset",
        "same-seat": "caller is the retired seat",
        "relative": "CLEANUP_ITEMS_REGISTRY must be absolute",
        "dash-path": "CLEANUP_ITEMS_REGISTRY must be absolute",
        "help": "CLEANUP_ITEMS_REGISTRY must be absolute",
        "dash-n": "CLEANUP_ITEMS_REGISTRY must be absolute",
        "double-dash": "CLEANUP_ITEMS_REGISTRY must be absolute",
        "dash-seat": "CLEANUP_SEAT is invalid",
    }
    reason = reasons.get(
        form, "exit 2: worktree-sweep: cleanup_transfer refused: caller registry does not "
        "rebuild from its scratch and seat (canonical path required)",
    )
    # A refusal before any transfer ran is "not transferred"; a transfer
    # that ran and refused (exit 2) is named "incomplete".
    outcome = (
        "cleanup rows not transferred from seat to the caller" if form in reasons
        else "cleanup transfer from seat to the caller incomplete"
    )
    assert result.stderr.splitlines() == [
        f"warning: {outcome}: {reason}; "
        "plan lines that follow were checked for the retired seat and will not pass "
        "the guard when the caller runs them"
    ], result.stderr
    assert "cleanup_transfer:" not in result.stdout
    assert (case["registry"].read_bytes(), case["caller"].read_bytes()) == before
    assert not (case["caller"].parent / "inherited-roots.tsv").exists()
