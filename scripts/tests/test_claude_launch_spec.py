from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from test_launch_seat_refusals import Harness


ROOT = Path(__file__).resolve().parents[2]
LAUNCH = ROOT / "scripts" / "launch-seat.sh"
SWITCH = "LAUNCH_SEAT_CLAUDE_SETTINGS"
SETTINGS = '{"enableArtifact":false,"skillListingMaxDescChars":60}'
MARKER = "marker-7c1e"
REFUSED_VALUES = {
    "empty": "",
    "upper-case": "ON",
    "mixed-case": "Off",
    "leading-space": " on",
    "trailing-space": "on ",
    "trailing-newline": "on\n",
    "the-literal": SETTINGS,
    "marker-word": f"on {MARKER}",
}


def test_claude_argv_and_readiness_pattern_are_byte_exact(tmp_path: Path) -> None:
    cwd = tmp_path / "cwd"
    home = tmp_path / "home"
    brief = tmp_path / "brief.md"
    cwd.mkdir()
    home.mkdir()
    brief.write_text("fixture input\n", encoding="utf-8")
    env = os.environ.copy()
    env.update(HOME=str(home), LAUNCH_SEAT_SOT_REPOS="fixture-never-shared")
    env.pop(SWITCH, None)

    result = subprocess.run(
        [
            str(LAUNCH),
            "launch",
            "--kind",
            "MERGE",
            "--harness",
            "claude",
            "--model",
            "claude-opus-5",
            "--effort",
            "medium",
            "--cwd",
            str(cwd),
            "--brief",
            str(brief),
            "--scratch",
            str(tmp_path / "scratch"),
            "--name",
            "claude-spec",
            "--dry-run",
            "--no-census",
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )

    observed = "\n".join(
        line
        for line in result.stdout.splitlines()
        if line.startswith(("claude ", "DRY-RUN pgrep "))
    )
    expected = (
        "claude --model claude-opus-5 --name claude-spec --effort medium\n"
        r"DRY-RUN pgrep -f -- \^\(\[\^\[:space:\]\]\*/\)\?claude"
        r"\(\[\[:space:\]\]+\[\^\[:space:\]\]+\)\*"
        r"\[\[:space:\]\]+--model\[\[:space:\]\]+claude-opus-5"
        r"\(\[\[:space:\]\]+\[\^\[:space:\]\]+\)\*\$"
    )
    assert observed == expected


@pytest.fixture
def h():
    harness = Harness()
    try:
        yield harness
    finally:
        harness.close()


def launch(h: Harness, args: list[str], switch: str | None) -> subprocess.CompletedProcess[str]:
    """Run the launcher with the switch set to a value, or removed when None."""
    env = h.base_env()
    env.pop(SWITCH, None)
    if switch is not None:
        env[SWITCH] = switch
    return subprocess.run(
        [str(LAUNCH), *args], cwd=h.cwd, env=env, text=True, capture_output=True,
        timeout=30, check=False,
    )


def claude_args(h: Harness, **overrides) -> list[str]:
    return h.launch_args(harness="claude", model="claude-opus-5-5", thinking=None, **overrides)


def start_line(result: subprocess.CompletedProcess[str]) -> str:
    """The one line of a dry run that is not a DRY-RUN preview."""
    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if not line.startswith("DRY-RUN ")]
    assert len(lines) == 1, result.stdout
    return lines[0]


def git_repo_with_origin_main(h: Harness) -> Path:
    repo = h.git_repo()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for command in (["commit", "-q", "--allow-empty", "-m", "init"],
                    ["update-ref", "refs/remotes/origin/main", "HEAD"]):
        subprocess.run([*git, *command], env=h.base_env(), check=True, capture_output=True)
    return repo


def plain_case(h: Harness) -> tuple[list[str], str]:
    return claude_args(h), "claude --model claude-opus-5-5 --name DI10-fixture --effort medium"


def sandboxed_case(h: Harness) -> tuple[list[str], str]:
    repo = git_repo_with_origin_main(h).resolve()
    home = getattr(h, "home").resolve()
    (home / ".claude.json").write_text(
        json.dumps({"projects": {str(repo): {"hasTrustDialogAccepted": True}}}), encoding="utf-8")
    cwd = h.root.resolve() / "seat-wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "wt", str(cwd)],
                   env=h.base_env(), check=True, capture_output=True)
    scratch = h.root.resolve() / "scratch"
    slug = "".join(ch if ch.isascii() and ch.isalnum() else "-" for ch in str(cwd))
    roots = (cwd, repo / ".git", home / ".claude/projects" / slug,
             home / ".claude/session-env/SESSION", scratch, repo / ".git/worktrees/seat-wt")
    rendered = "\\,".join(f'\\"{root}\\"' for root in roots)
    expected = (
        f"CLAUDE_SEAT_UNATTENDED=1 SEAT_SCRATCH={scratch} codex sandbox"
        ' -c sandbox_mode=\\"workspace-write\\"'
        " -c sandbox_workspace_write.network_access=true"
        f" -c sandbox_workspace_write.writable_roots=\\[{rendered}\\]"
        " -- claude --model claude-opus-5-5 --name DI10-fixture --effort medium"
        " --session-id SESSION"
    )
    return claude_args(h, cwd=cwd) + ["--sandbox"], expected


CLAUDE_FORMS = {"plain": plain_case, "sandboxed": sandboxed_case}


def without_session_id(line: str) -> str:
    """The start line with the session id this launch minted replaced by SESSION."""
    words = shlex.split(line)
    if "--session-id" not in words:
        return line
    return line.replace(words[words.index("--session-id") + 1], "SESSION")


@pytest.mark.parametrize("form", CLAUDE_FORMS)
@pytest.mark.parametrize("switch", [None, "off"], ids=["unset", "off"])
def test_switch_unset_or_off_leaves_the_claude_start_line_unchanged(
    h: Harness, form: str, switch: str | None
) -> None:
    args, expected = CLAUDE_FORMS[form](h)
    assert without_session_id(start_line(launch(h, args, switch))) == expected


@pytest.mark.parametrize("form", CLAUDE_FORMS)
def test_switch_on_adds_the_fixed_settings_once(h: Harness, form: str) -> None:
    args, expected = CLAUDE_FORMS[form](h)
    line = without_session_id(start_line(launch(h, args, "on")))
    assert line.count("--settings") == 1, line
    # Everything before the argument is the unchanged line, and it comes last.
    assert line.startswith(expected + " --settings "), line
    assert shlex.split(line) == [*shlex.split(expected), "--settings", SETTINGS]


def assert_refused(h: Harness, result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert MARKER not in result.stdout + result.stderr
    assert result.stderr == "launch_seat_claude_settings_invalid\n"
    assert result.stdout == ""
    assert not (h.root / "scratch").exists(), "a refused launch created its scratch"


@pytest.mark.parametrize("target", ["cwd", "worktree"])
@pytest.mark.parametrize("value", REFUSED_VALUES.values(), ids=REFUSED_VALUES)
def test_any_other_switch_value_is_refused_before_anything_is_created(
    h: Harness, value: str, target: str
) -> None:
    args = claude_args(h)
    destination = h.root / "new-worktree"
    if target == "worktree":
        index = args.index("--cwd")
        args[index:index + 2] = ["--worktree", f"{git_repo_with_origin_main(h)}:{destination}"]
    assert_refused(h, launch(h, args, value))
    assert not destination.exists()
    # The same launch without the value goes through and prints, so the empty
    # output above comes from the refusal alone.
    accepted = launch(h, args, None)
    assert accepted.returncode == 0, accepted.stderr
    assert ("BASE origin/main " in accepted.stdout) == (target == "worktree"), accepted.stdout


@pytest.mark.parametrize("switch", [None, "off", "on"], ids=["unset", "off", "on"])
def test_omp_start_line_ignores_the_switch(h: Harness, switch: str | None) -> None:
    args = h.launch_args() + ["--hook", str(h.brief)]
    assert start_line(launch(h, args, switch)) == (
        f"omp --cwd {h.cwd} --model openai/gpt-test --thinking high --hook {h.brief}"
    )


@pytest.mark.parametrize("value", REFUSED_VALUES.values(), ids=REFUSED_VALUES)
def test_omp_launch_refuses_any_other_switch_value(h: Harness, value: str) -> None:
    assert_refused(h, launch(h, h.launch_args(), value))


@pytest.mark.parametrize("command", [
    "relay", "watch", "census", "extract", "acknowledge", "retire", "accept-handoff", "--help",
])
def test_other_commands_ignore_the_switch(h: Harness, command: str) -> None:
    args = [command] if command == "--help" else [command, "--unknown"]
    unset, other = (launch(h, args, value) for value in (None, MARKER))
    assert (other.returncode, other.stdout, other.stderr) == (
        unset.returncode, unset.stdout, unset.stderr)
    assert "launch_seat_claude_settings_invalid" not in other.stderr
