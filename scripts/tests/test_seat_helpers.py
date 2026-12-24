"""The `log.sh` / `ping.sh` helpers launch-seat.sh installs into a DIRECTOR / ROLL scratch.

A seat that appends a state line or sends a ping with prose on the command line
trips the guards' indirection and redirection prompts, and the caller's own shell
evaluates any substitution in that prose before the helper sees it. Both helpers
therefore take their text from a file. These tests pin the tools that remove that
command shape.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_launch_seat_director import DirectorFixture

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lanes" / "tests"))
from usage_engine_setup import declare_scratch_engine  # noqa: E402
SEAT_LOG = ROOT / "scripts" / "seat-log.sh"
SEAT_PING = ROOT / "scripts" / "seat-ping.sh"
NEEDS_ANDREW = ROOT / "launchd-kit" / "notify-owner.sh"
STAMPED = r"^- \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z "
SKILL = ROOT / "skills" / "launch-seat" / "SKILL.md"
CARDS = ROOT / "skills" / "orchestrate" / "references" / "seat-cards"


def run_bash(script: Path, *args: str, cwd: Path, env: dict[str, str] | None = None, stdin: str = ""):
    full_env = os.environ.copy()
    full_env.update(env or {})
    return subprocess.run(
        ["bash", str(script), *args],
        cwd=cwd,
        env=full_env,
        input=stdin,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )


@pytest.fixture()
def scratch(tmp_path: Path) -> Path:
    target = tmp_path / "scratch"
    target.mkdir()
    shutil.copy2(SEAT_LOG, target / "log.sh")
    shutil.copy2(SEAT_PING, target / "ping.sh")
    (target / "notify-owner.path").write_text(f"{NEEDS_ANDREW}\n", encoding="utf-8")
    return target


def roll_engine(fixture: DirectorFixture) -> dict[str, str]:
    """A ROLL launch pins a non-Claude id, so its model guard needs a declared
    engine under the fixture's own config home."""
    config_home = fixture.root.resolve() / "xdg"
    declare_scratch_engine(fixture.root / "engine", config_home)
    return {"XDG_CONFIG_HOME": str(config_home)}


# ---------------------------------------------------------------- launcher install


@pytest.mark.parametrize("kind", ["DIRECTOR", "ROLL"])
def test_launcher_installs_log_and_ping_helpers(kind: str) -> None:
    fixture = DirectorFixture()
    try:
        env = roll_engine(fixture) if kind == "ROLL" else None
        result = fixture.run(kind=kind, mode="attended" if kind == "DIRECTOR" else None, env_overrides=env)
        scratch_dir = fixture.root / "scratch"
        assert result.returncode == 0, result.stderr
        for installed, source in (("log.sh", SEAT_LOG), ("ping.sh", SEAT_PING)):
            target = scratch_dir / installed
            assert target.is_file(), f"{kind} launch did not install {installed} into its scratch"
            assert os.access(target, os.X_OK), f"{installed} is not executable"
            assert target.read_bytes() == source.read_bytes(), f"{installed} differs from {source.name}"
        recorded = (scratch_dir / "notify-owner.path").read_text(encoding="utf-8").strip()
        expected = fixture.toolkit / "launchd-kit" / "notify-owner.sh"
        assert os.path.realpath(recorded) == os.path.realpath(expected), recorded
        assert os.path.isabs(recorded), recorded
    finally:
        fixture.close()


@pytest.mark.parametrize("missing", ["seat-log.sh", "seat-ping.sh"])
def test_launcher_refuses_when_helper_source_is_missing(missing: str) -> None:
    fixture = DirectorFixture()
    try:
        (fixture.toolkit / "scripts" / missing).unlink()
        result = fixture.run(kind="ROLL", env_overrides=roll_engine(fixture))
        assert result.returncode == 2, result.stderr
        assert "launch_seat_seat_helper_missing" in result.stderr, result.stderr
    finally:
        fixture.close()


SENTINEL = "untouched by the launcher\n"


@pytest.mark.parametrize("name", ["log.sh", "ping.sh", "notify-owner.path"])
def test_launcher_refuses_a_symlinked_helper_in_the_scratch(name: str) -> None:
    fixture = DirectorFixture()
    try:
        scratch_dir = fixture.root / "scratch"
        scratch_dir.mkdir()
        target = fixture.root / "elsewhere"
        target.write_text(SENTINEL, encoding="utf-8")
        (scratch_dir / name).symlink_to(target)
        result = fixture.run(kind="ROLL", env_overrides=roll_engine(fixture))
        assert result.returncode == 2, result.stderr
        assert "launch_seat_scratch_unsafe" in result.stderr, result.stderr
        assert target.read_text(encoding="utf-8") == SENTINEL, f"the install wrote through the {name} symlink"
    finally:
        fixture.close()


def test_launcher_records_an_absolute_path_for_a_relative_notifier() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(
            kind="ROLL",
            env_overrides={**roll_engine(fixture), "LAUNCH_SEAT_NEEDS_ANDREW": "rel/notify-owner.sh"},
        )
        assert result.returncode == 0, result.stderr
        recorded = (fixture.root / "scratch" / "notify-owner.path").read_text(encoding="utf-8").strip()
        assert os.path.isabs(recorded), f"notify-owner.path holds a relative path: {recorded}"
        assert recorded.endswith("/rel/notify-owner.sh"), recorded
        assert os.path.realpath(Path(recorded).parent.parent) == os.path.realpath(fixture.cwd), recorded
    finally:
        fixture.close()


# ---------------------------------------------------------------- hand-started seats


def attach(fixture: DirectorFixture, scratch_dir: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    """The documented attach command's watch step, against the fixture's launcher copy."""
    scratch_dir.mkdir(exist_ok=True)
    shutil.copy2(ROOT / "scripts" / "wait-reply.py", scratch_dir / "wait-reply.py")
    (scratch_dir / "done.txt").write_text("finished\n", encoding="utf-8")
    return subprocess.run(
        [str(fixture.launch), "watch", "--scratch", str(scratch_dir), *flags, "--timeout-min", "1"],
        cwd=fixture.cwd,
        env=os.environ.copy(),
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )


WAIT_REPLY = ROOT / "scripts" / "wait-reply.py"
# Runs wait-reply.py in an interpreter whose select module has no kqueue, as on Linux.
WITHOUT_KQUEUE = """
import runpy, select, sys
if hasattr(select, "kqueue"):
    del select.kqueue
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
# The same, on a made-up clock: only a sleep moves the time, and one that takes
# it to ARRIVES puts the awaited file there. A sleep past the deadline fails.
ON_A_MADE_UP_CLOCK = """
import os, pathlib, sys, time
now, arrives, deadline = [0.0], float(os.environ["ARRIVES"]), float(os.environ["WAIT_REPLY_TIMEOUT_SECONDS"])
def sleep(seconds):
    assert 0 < seconds <= 1, f"slept {seconds}"
    now[0] += seconds
    assert now[0] <= deadline, "slept past the deadline"
    if now[0] >= arrives:
        pathlib.Path(sys.argv[1], "done.txt").touch()
time.monotonic, time.sleep = lambda: now[0], sleep
""" + WITHOUT_KQUEUE


@pytest.fixture(params=["as-is", "without-kqueue"])
def waiter(request):
    """Starts wait-reply.py as this machine runs it, and with kqueue taken away."""
    started = []

    def start(folder: Path, seconds: int, *names: str) -> subprocess.Popen[str]:
        prefix = [] if request.param == "as-is" else ["-c", WITHOUT_KQUEUE]
        started.append(subprocess.Popen(
            [sys.executable, *prefix, str(WAIT_REPLY), str(folder), *names],
            env={**os.environ, "WAIT_REPLY_TIMEOUT_SECONDS": str(seconds)},
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ))
        return started[-1]

    yield start
    for process in started:
        process.kill()
        process.wait()


def test_wait_reply_prints_a_file_that_arrives(waiter, tmp_path: Path) -> None:
    process = waiter(tmp_path, 120, "done.txt", "ask-1.md")
    time.sleep(1)
    assert process.poll() is None, process.communicate()
    (tmp_path / "ask-1.md").write_text("a question\n", encoding="utf-8")
    # Far from the deadline: the wait notices the file, it does not sleep it out.
    out, err = process.communicate(timeout=30)
    assert (process.returncode, out, err) == (0, "ask-1.md\n", "")


def test_wait_reply_gives_up_at_its_deadline(waiter, tmp_path: Path) -> None:
    started = time.monotonic()
    process = waiter(tmp_path, 1, "done.txt")
    out, err = process.communicate(timeout=30)
    assert (process.returncode, out, err) == (1, "", "")
    assert time.monotonic() - started >= 1


@pytest.mark.parametrize("arrives, answer", [("9.9", (0, "done.txt\n", "")), ("10", (0, "done.txt\n", "")),
                                             ("11", (1, "", ""))],
                         ids=["in-the-last-interval", "at-the-deadline", "never"])
def test_wait_reply_without_kqueue_looks_once_more_at_the_deadline(
    tmp_path: Path, arrives: str, answer: tuple[int, str, str]
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", ON_A_MADE_UP_CLOCK,
         str(WAIT_REPLY), str(tmp_path), "done.txt"],
        env={**os.environ, "WAIT_REPLY_TIMEOUT_SECONDS": "10", "ARRIVES": arrives},
        text=True, capture_output=True, timeout=30, check=False,
    )
    assert (result.returncode, result.stdout, result.stderr) == answer


def documented_attach_command() -> str:
    section = SKILL.read_text(encoding="utf-8").split("## Attach the watcher after birth", 1)[1]
    fence = re.search(r"```sh\n(.*?)\n```", section, re.S)
    assert fence, "SKILL.md has no sh command under Attach the watcher after birth"
    return fence.group(1)


def test_attach_path_installs_the_same_helpers_as_a_launch() -> None:
    fixture = DirectorFixture()
    try:
        manual = fixture.root / "manual-scratch"
        result = attach(fixture, manual, "--install-helpers")
        assert result.returncode == 0, result.stderr
        assert result.stdout.startswith("done.txt: finished"), result.stdout
        for installed, source in (("log.sh", SEAT_LOG), ("ping.sh", SEAT_PING)):
            target = manual / installed
            assert target.is_file(), f"watch --install-helpers did not install {installed}"
            assert os.access(target, os.X_OK), f"{installed} is not executable"
            assert target.read_bytes() == source.read_bytes(), f"{installed} differs from {source.name}"
        recorded = (manual / "notify-owner.path").read_text(encoding="utf-8").strip()
        assert os.path.isabs(recorded), recorded
        assert os.path.realpath(recorded) == os.path.realpath(fixture.toolkit / "launchd-kit" / "notify-owner.sh")
        message = manual / "line.txt"
        message.write_text("hand-started seat logs\n", encoding="utf-8")
        logged = run_bash(manual / "log.sh", str(message), cwd=fixture.cwd)
        assert logged.returncode == 0, logged.stderr
        assert (manual / "tick-log.md").read_text(encoding="utf-8").endswith(" hand-started seat logs\n")
    finally:
        fixture.close()


def test_attach_path_refuses_a_symlinked_helper_in_the_scratch() -> None:
    fixture = DirectorFixture()
    try:
        manual = fixture.root / "manual-scratch"
        manual.mkdir()
        target = fixture.root / "elsewhere"
        target.write_text(SENTINEL, encoding="utf-8")
        (manual / "ping.sh").symlink_to(target)
        result = attach(fixture, manual, "--install-helpers")
        assert result.returncode == 2, result.stderr
        assert "launch_seat_scratch_unsafe" in result.stderr, result.stderr
        assert target.read_text(encoding="utf-8") == SENTINEL, "the install wrote through the ping.sh symlink"
    finally:
        fixture.close()


def test_attach_path_refuses_a_scratch_that_is_itself_a_symlink() -> None:
    fixture = DirectorFixture()
    try:
        real = fixture.root / "real-scratch"
        real.mkdir()
        link = fixture.root / "linked-scratch"
        link.symlink_to(real, target_is_directory=True)
        result = attach(fixture, link, "--install-helpers")
        assert result.returncode == 2, result.stderr
        assert "launch_seat_scratch_unsafe" in result.stderr, result.stderr
        for name in ("log.sh", "ping.sh", "notify-owner.path"):
            assert not (real / name).exists(), f"the install wrote {name} through the symlinked scratch"
    finally:
        fixture.close()


def test_documented_attach_command_installs_the_helpers() -> None:
    command = documented_attach_command()
    tokens = shlex.split(command)
    assert "watch" in tokens and "--install-helpers" in tokens, command
    assert tokens.index("--install-helpers") > tokens.index("watch"), command
    assert any(t.endswith("/wait-reply.py") for t in tokens), command
    director = (CARDS / "director.md").read_text(encoding="utf-8")
    assert command in director, "director.md carries a different attach command than SKILL.md"


# ---------------------------------------------------------------- log.sh


def write_line(scratch: Path, content: str, name: str = "line.txt") -> Path:
    path = scratch / name
    path.write_text(content, encoding="utf-8")
    return path


def test_log_appends_one_stamped_line(scratch: Path) -> None:
    first = run_bash(scratch / "log.sh", str(write_line(scratch, "pushed the branch\n")), cwd=scratch)
    second = run_bash(scratch / "log.sh", str(write_line(scratch, "second entry")), cwd=scratch)
    assert first.returncode == 0 and second.returncode == 0, first.stderr + second.stderr
    lines = (scratch / "tick-log.md").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2, lines
    assert re.match(STAMPED + r"pushed the branch$", lines[0]), lines[0]
    assert re.match(STAMPED + r"second entry$", lines[1]), lines[1]


def test_log_multiline_text_is_one_line(scratch: Path) -> None:
    line = write_line(scratch, "alpha\nbeta\r\ngamma\n\n")
    result = run_bash(scratch / "log.sh", str(line), cwd=scratch)
    assert result.returncode == 0, result.stderr
    content = (scratch / "tick-log.md").read_text(encoding="utf-8")
    assert content.count("\n") == 1, repr(content)
    assert re.match(STAMPED + r"alpha beta {1,2}gamma\n$", content), repr(content)


def test_log_writes_substitutions_literally_through_a_real_shell(scratch: Path, tmp_path: Path) -> None:
    work = tmp_path / "cwd"
    work.mkdir()
    side_a = work / "SIDE_A"
    side_b = work / "SIDE_B"
    text = f"pushed $(touch {side_a}) `touch {side_b}` $HOME ; rm -rf ~"
    line = write_line(scratch, text)
    # The card-shaped command line, run by a shell: the text is in the file, so the
    # shell has no substitution to evaluate before log.sh runs.
    command = f"bash {shlex.quote(str(scratch / 'log.sh'))} {shlex.quote(str(line))}"
    result = subprocess.run(
        ["bash", "-c", command], cwd=work, text=True, capture_output=True, timeout=30, check=False
    )
    assert result.returncode == 0, result.stderr
    assert not side_a.exists(), "command substitution in the text was evaluated"
    assert not side_b.exists(), "backtick substitution in the text was evaluated"
    logged = (scratch / "tick-log.md").read_text(encoding="utf-8").rstrip("\n")
    assert logged.endswith(" " + text), logged


@pytest.mark.parametrize("args", [(), ("one", "two"), ("pushed the branch",), ("--help",)])
def test_log_text_on_the_command_line_or_bad_count_exits_2(scratch: Path, args: tuple[str, ...]) -> None:
    write_line(scratch, "a line\n")
    result = run_bash(scratch / "log.sh", *args, cwd=scratch)
    assert result.returncode == 2, result.stderr
    assert result.stderr.startswith("usage:"), result.stderr
    assert not (scratch / "tick-log.md").exists()


def test_log_missing_empty_or_blank_text_file_exits_2(scratch: Path) -> None:
    for bad in (scratch / "nope.txt", write_line(scratch, "", "empty.txt"), write_line(scratch, " \n\n", "blank.txt")):
        result = run_bash(scratch / "log.sh", str(bad), cwd=scratch)
        assert result.returncode == 2, (bad.name, result.stderr)
        assert result.stderr.startswith("usage:"), result.stderr
    directory = run_bash(scratch / "log.sh", str(scratch), cwd=scratch)
    assert directory.returncode == 2, directory.stderr
    assert not (scratch / "tick-log.md").exists()


def test_log_refuses_a_symlinked_text_file(scratch: Path, tmp_path: Path) -> None:
    real = tmp_path / "real.txt"
    real.write_text("secret line\n", encoding="utf-8")
    link = scratch / "link.txt"
    link.symlink_to(real)
    result = run_bash(scratch / "log.sh", str(link), cwd=scratch)
    assert result.returncode == 2, result.stderr
    assert "symlinked text file" in result.stderr, result.stderr
    assert not (scratch / "tick-log.md").exists()


def test_log_refuses_to_write_through_a_symlinked_tick_log(scratch: Path, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.md"
    target.write_text(SENTINEL, encoding="utf-8")
    (scratch / "tick-log.md").symlink_to(target)
    result = run_bash(scratch / "log.sh", str(write_line(scratch, "must not land\n")), cwd=scratch)
    assert result.returncode == 1, result.stderr
    assert "refusing to write through a symlink" in result.stderr, result.stderr
    assert target.read_text(encoding="utf-8") == SENTINEL, "log.sh wrote through the tick-log.md symlink"


def test_log_unwritable_file_exits_nonzero_with_one_stderr_line(scratch: Path) -> None:
    (scratch / "tick-log.md").mkdir()
    result = run_bash(scratch / "log.sh", str(write_line(scratch, "cannot land\n")), cwd=scratch)
    assert result.returncode == 1, result.stderr
    assert len(result.stderr.strip().splitlines()) == 1, result.stderr


def test_cards_name_the_file_form_of_the_helpers() -> None:
    for card in ("director.md", "roll.md"):
        body = (CARDS / card).read_text(encoding="utf-8")
        assert "bash <scratch>/log.sh <file>" in body, f"{card} does not name the file form of log.sh"
        assert "bash <scratch>/ping.sh <file>" in body, f"{card} does not name the file form of ping.sh"
        assert 'log.sh "<text>"' not in body, f"{card} still documents the argv form of log.sh"


# ---------------------------------------------------------------- ping.sh

DRY = {"NOTIFY_OWNER_DRY_RUN": "1"}


def write_message(scratch: Path, text: str) -> Path:
    path = scratch / "msg.txt"
    path.write_text(text, encoding="utf-8")
    return path


def test_ping_sends_ask_and_detail_to_the_notifier(scratch: Path) -> None:
    message = write_message(scratch, "Approve the merge?\ndetail line one\ndetail line two\n")
    result = run_bash(scratch / "ping.sh", str(message), cwd=scratch, env=DRY)
    assert result.returncode == 0, result.stderr
    assert "**NEEDS ANDREW** — Approve the merge?" in result.stderr, result.stderr
    assert "**Ask:** Approve the merge?" in result.stderr, result.stderr
    assert "detail line one\\ndetail line two" in result.stderr, result.stderr
    assert '"title": "Needs Andrew"' in result.stderr, result.stderr


def test_ping_passes_fyi_through(scratch: Path) -> None:
    message = write_message(scratch, "Batch merged\nPR 1 and PR 2\n")
    result = run_bash(scratch / "ping.sh", str(message), "--fyi", cwd=scratch, env=DRY)
    assert result.returncode == 0, result.stderr
    assert '"title": "FYI"' in result.stderr, result.stderr
    assert '"content": "**FYI** — Batch merged"' in result.stderr, result.stderr


def test_ping_sends_substitutions_literally(scratch: Path, tmp_path: Path) -> None:
    work = tmp_path / "cwd"
    work.mkdir()
    side_a = work / "SIDE_A"
    side_b = work / "SIDE_B"
    message = write_message(
        scratch, f"ask $(touch {side_a}) `touch {side_b}`\ndetail $(touch {side_a})\n"
    )
    result = run_bash(scratch / "ping.sh", str(message), cwd=work, env=DRY)
    assert result.returncode == 0, result.stderr
    assert not side_a.exists(), "command substitution in the message was evaluated"
    assert not side_b.exists(), "backtick substitution in the message was evaluated"
    assert f"ask $(touch {side_a})" in result.stderr, result.stderr


def test_ping_ask_that_is_exactly_a_notifier_flag_is_still_the_ask(scratch: Path) -> None:
    # Without the `--` ping.sh puts before the ask, `-h` prints the notifier's help
    # and a bare `--fyi` is read as the flag with no ask at all (exit 2).
    for ask in ("-h", "--fyi"):
        message = write_message(scratch, f"{ask}\n")
        result = run_bash(scratch / "ping.sh", str(message), cwd=scratch, env=DRY)
        assert result.returncode == 0, (ask, result.stderr)
        assert '"title": "Needs Andrew"' in result.stderr, (ask, result.stderr)
        assert f"**NEEDS ANDREW** — {ask}" in result.stderr, (ask, result.stderr)
        assert f"**Ask:** {ask}" in result.stderr, (ask, result.stderr)


def test_ping_missing_or_empty_file_exits_2(scratch: Path) -> None:
    missing = run_bash(scratch / "ping.sh", str(scratch / "nope.txt"), cwd=scratch, env=DRY)
    assert missing.returncode == 2, missing.stderr
    assert missing.stderr.startswith("usage:"), missing.stderr
    empty = write_message(scratch, "")
    assert run_bash(scratch / "ping.sh", str(empty), cwd=scratch, env=DRY).returncode == 2
    blank_ask = write_message(scratch, "   \ndetail only\n")
    assert run_bash(scratch / "ping.sh", str(blank_ask), cwd=scratch, env=DRY).returncode == 2


@pytest.mark.parametrize("args", [(), ("a", "b"), ("msg.txt", "--loud"), ("msg.txt", "--fyi", "extra")])
def test_ping_bad_arguments_exit_2(scratch: Path, args: tuple[str, ...]) -> None:
    write_message(scratch, "an ask\n")
    translated = tuple(str(scratch / a) if a == "msg.txt" else a for a in args)
    result = run_bash(scratch / "ping.sh", *translated, cwd=scratch, env=DRY)
    assert result.returncode == 2, result.stderr
    assert result.stderr.startswith("usage:"), result.stderr


def test_ping_without_a_recorded_notifier_fails_loudly(scratch: Path) -> None:
    (scratch / "notify-owner.path").unlink()
    message = write_message(scratch, "an ask\n")
    result = run_bash(scratch / "ping.sh", str(message), cwd=scratch, env=DRY)
    assert result.returncode == 1, result.stderr
    assert "notifier not found" in result.stderr, result.stderr
