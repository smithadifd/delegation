"""install.sh --seats: link the seats beside an installed loop, register the close launcher on request, remove both.

Each case builds a small tagged repository and an account, with the builders of
the loop's install tests. A stand-in takes the place of cmux, and another that of
the launcher a fresh close starts. No case uses the network.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import time
import types
from collections.abc import Callable
from pathlib import Path

import pytest

from test_install_loop import (
    LOOP_LINKS, Account, assert_ended_with, assert_refused, commit_all, git, listing, load_installer, make_account,
    make_release, make_skills, run_install, stop_at, without_folders, write,
)
from test_launch_seat_director import DirectorFixture, kickoff_pointer
from test_launch_seat_work_kind import SeatFixture

ROOT = Path(__file__).resolve().parents[2]
CARDS = "skills/orchestrate/references/seat-cards"
SEATS_LINKS = ("skills/launch-seat", "skills/seat-retro")
LAUNCHER = "scripts/launch-seat.sh"
NAME = "session-launch.json"
RECORD = "session-launch.seats-install"
FLAG = ("--seats", "--register-close-launcher")
REMOVE = ("--seats", "--remove")
SEATS_STEP = "run bash install.sh --seats --remove"
MANUAL = "a fresh close prints the manual command"
REFUSED = "a fresh close refuses, because the file is no usable registration"
OTHER_CONFIG = "if you installed with another XDG_CONFIG_HOME, run the removal with it first"
NONE_NAMED = f"No {NAME} found there names this checkout"
REMOVED_LAST = "Removed the seats: what the records say this checkout installed"
NOTHING_LAST = "Removed nothing: no record here says this checkout installed the seats"
TEMPORARY = re.compile(r"/\.(?:session-launch\.json|session-launch\.seats-install|\.seats-install-links\.json)"
                       r"\.[0-9a-f]{16}$")


def executable(path: Path, body: str) -> Path:
    write(path, "#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


def add_seats(release: Path, tag: str | None = "v1.2.3", *, mode: int = 0o755, launcher: bool = True) -> Path:
    """Give a release the seats targets, a stand-in launcher and the real close socket."""
    for target in SEATS_LINKS:
        write(release / target / "SKILL.md", f"{target}\n")
    if launcher:
        executable(release / LAUNCHER, 'echo "this checkout: $*"\n').chmod(mode)
    for name in ("scripts/session-launch.sh", "scripts/session_launch.py", "skills/_lib/overrides.py"):
        (release / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, release / name)
    commit_all(release, tag)
    return release


def with_cmux(account: Account, body: str) -> None:
    executable(account.folder.parent / "tools/cmux", body)
    account.env["PATH"] = f"{account.folder.parent / 'tools'}{os.pathsep}{os.environ['PATH']}"


@pytest.fixture
def account(tmp_path: Path) -> Account:
    account = make_account(tmp_path)
    with_cmux(account, 'echo "cmux 0.65.2"\n')
    return account


@pytest.fixture
def skills(tmp_path: Path, account: Account) -> tuple[Path, str]:
    return make_skills(tmp_path, account)


@pytest.fixture
def release(tmp_path: Path, skills: tuple[Path, str]) -> Path:
    return add_seats(make_release(tmp_path, skills[1], tag=None))


@pytest.fixture
def looped(release: Path, account: Account) -> Path:
    """The release, with its loop installed."""
    succeed(release, account, "--loop")
    return release


@pytest.fixture
def local(looped: Path, account: Account, monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """The installer loaded into this process, in the account's environment."""
    monkeypatch.setattr(os, "environ", account.env.copy())
    monkeypatch.chdir(account.folder.parent)
    return load_installer()


def succeed(release: Path, account: Account, *args: str, **env: str) -> str:
    done = run_install(release, account, *args, **env)
    assert done.returncode == 0, done.stderr
    return done.stdout


def refused(release: Path, account: Account, name: str, *args: str, **env: str) -> str:
    """The message of a run that refuses by name and changes nothing."""
    before = account.listing()
    done = run_install(release, account, *args, **env)
    assert_refused(done, name)
    assert account.listing() == before, "a refused run changed the account"
    return done.stderr


def config(account: Account, name: str = NAME, folder: str = "harness-core") -> Path:
    return account.config / folder / name


def seat_links(account: Account) -> list[Path]:
    return [account.claude / link for link in SEATS_LINKS]


def link_record(account: Account) -> Path:
    return account.claude / ".seats-install-links.json"


def registration(release: Path) -> bytes:
    return (json.dumps({"launcher": f"{release}/{LAUNCHER}"}) + "\n").encode()


def entries(account: Account) -> dict[str, str]:
    """The account without folders and without what a killed run leaves behind."""
    return {path: value for path, value in without_folders(account.listing()).items() if not TEMPORARY.search(path)}


def now_runs(release: Path) -> str:
    return f"every fresh close will now run {release}/{LAUNCHER}\n"


def close(release: Path, account: Account) -> subprocess.CompletedProcess[str]:
    brief = account.folder.parent / "brief.md"
    write(brief, "packet\n")
    return subprocess.run(
        ["bash", str(release / "scripts/session-launch.sh"), "close", "--no-worked-rows", "--harness", "claude",
         "--model", "a-model", "--name", "a-close", "--brief", str(brief), "--scratch", str(brief.parent),
         "--cwd", str(brief.parent)],
        cwd=account.folder.parent, env=account.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)


def close_outcome(release: Path, account: Account) -> str:
    """What the real close socket does: print the manual command, start a program, or refuse."""
    done = close(release, account)
    if done.returncode == 2 and done.stderr.startswith("session_launch_declaration_invalid"):
        return "refused"
    assert done.returncode == 0, done.stderr
    if " && claude --model a-model " in done.stdout:
        return "manual"
    assert "launch --kind CLOSE --harness claude --model a-model" in done.stdout, done.stdout
    return "accepted"


def assert_removal_words(output: str, account: Account, last: str, named: Path | None = None) -> None:
    """Where the removal looked, what it found there, and no word that the checkout can go."""
    lines = output.splitlines()
    assert lines[-1] == last
    assert f"Looked for {NAME} in: {account.config}/harness-core, {account.config}/claude-toolkit" in lines
    assert OTHER_CONFIG in lines
    assert (NONE_NAMED in lines) is (named is None), output
    said = [line for line in lines if line.startswith("Still there, and it names a program in this checkout")]
    assert said == ([f"Still there, and it names a program in this checkout or cannot be read: {named}"]
                    if named else []), output
    assert not re.search(r"(can|may|safe to) (now )?(be )?(delete|remove)", output), output


def loop_last(release: Path) -> str:
    return f"Check any retained links before deleting this checkout by hand (including .skills-upstream): {release}"


def assert_both_removed(release: Path, account: Account, before: dict[str, str]) -> None:
    assert_removal_words(succeed(release, account, *REMOVE), account, REMOVED_LAST)
    assert_removal_words(succeed(release, account, "--loop", "--remove"), account, loop_last(release))
    assert entries(account) == before


# The fixtures


def test_git_in_an_account_refuses_every_real_host(
    account: Account, local: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the redirect and without it. The name is reserved, so a broken fixture finds no host either."""
    monkeypatch.setitem(os.environ, "LC_ALL", "C")
    for emptied in (False, True):
        if emptied:
            write(account.folder / ".gitconfig", "")
        for address, protocol in (("https://skills.invalid/example/skills.git", "https"),
                                  ("git@skills.invalid:example/skills.git", "ssh")):
            assert local.git(str(account.folder), "ls-remote", address) == (
                128, "", f"fatal: transport '{protocol}' not allowed")


# Install


def test_seats_adds_two_links_and_their_record_and_registers_nothing(looped: Path, account: Account) -> None:
    write(account.claude / "settings.json", "{}\n")
    before = account.listing()
    output = succeed(looped, account, "--seats")
    after = account.listing()
    assert {path: after[path] for path in before} == before
    added = {path: after[path] for path in after if path not in before}
    assert added.pop(str(link_record(account)))
    assert added == {str(account.claude / link): f"-> {looped}/{link}" for link in SEATS_LINKS}
    assert json.loads(link_record(account).read_bytes()) == [
        {"link": str(account.claude / link), "target": f"{looped}/{link}"} for link in SEATS_LINKS]
    assert output.splitlines()[-5:] == [
        'cmux --version answers "cmux 0.65.2"',
        f"Installed the seats from v1.2.3 ({git(looped, 'rev-parse', 'HEAD')}) in {looped}",
        f"Close launcher: none registered; {MANUAL}",
        "This command registers no close launcher",
        "bash install.sh --seats --register-close-launcher registers this checkout's launcher, "
        "and every fresh close will then run it",
    ]


@pytest.mark.parametrize("seats_first", [False, True])
def test_the_flag_also_registers_this_checkouts_launcher(looped: Path, account: Account, seats_first: bool) -> None:
    before = account.listing()
    if seats_first:
        succeed(looped, account, "--seats")
    output = succeed(looped, account, *FLAG)
    after = account.listing()
    assert {path: after[path] for path in before} == before
    assert set(after) - set(before) == {
        *map(str, seat_links(account)), str(link_record(account)), str(config(account)), str(config(account, RECORD))}
    assert config(account).read_bytes() == registration(looped)
    record = json.loads(config(account, RECORD).read_bytes())
    assert record == {"checkout": str(looped), "sha256": after[str(config(account))]}
    assert output.endswith(
        f"Close launcher: {config(account)} is there; a fresh close is handed to \"{looped}/{LAUNCHER}\" "
        f"(registration accepted, start not verified)\nThat is this checkout's launcher\n{now_runs(looped)}")
    assert "registers no close launcher" not in output and "Registered nothing" not in output


def test_a_real_close_starts_the_launcher_only_while_it_is_registered(looped: Path, account: Account) -> None:
    succeed(looped, account, "--seats")
    assert close_outcome(looped, account) == "manual"
    succeed(looped, account, *FLAG)
    done = close(looped, account)
    assert done.stdout.startswith("this checkout: launch --kind CLOSE --harness claude --model a-model --name a-close")
    succeed(looped, account, *REMOVE)
    assert close_outcome(looped, account) == "manual"


def test_a_launcher_someone_else_registered_stays_the_one_a_close_starts(looped: Path, account: Account) -> None:
    program = executable(account.folder.parent / "theirs", 'echo "theirs: $*"\n')
    write(config(account), json.dumps({"launcher": str(program)}))
    before = config(account).read_bytes()
    for args in (None, ("--seats",), FLAG, REMOVE):
        output = succeed(looped, account, *args) if args else ""
        assert close(looped, account).stdout.startswith("theirs: launch --kind CLOSE ")
        assert now_runs(looped) not in output
        if args and args != REMOVE:
            assert "That is another program, not this checkout's launcher\n" in output
            assert f'handed to "{program}"' in output
    assert config(account).read_bytes() == before and not config(account, RECORD).exists()


@pytest.mark.parametrize("args", [("--seats",), FLAG])
def test_the_pinned_skills_tree_and_the_network_are_never_used(looped: Path, account: Account, args: tuple) -> None:
    shutil.rmtree(looped / ".skills-upstream")
    write(account.folder / ".gitconfig", "")
    succeed(looped, account, *args, SKILLS_UPSTREAM_DIR="x")
    assert not (looped / ".skills-upstream").exists()


def test_a_missing_pin_does_not_stop_the_seats(looped: Path, account: Account) -> None:
    (looped / "skills-upstream.pin").unlink()
    commit_all(looped, "v1.2.4")
    succeed(looped, account, "--seats")


def test_spaces_in_the_account_and_configuration_folders(tmp_path: Path) -> None:
    account = make_account(tmp_path / "a b")
    with_cmux(account, "echo 1\n")
    release = add_seats(make_release(tmp_path, make_skills(tmp_path, account)[1], tag=None))
    before = entries(account)
    succeed(release, account, "--loop")
    assert now_runs(release) in succeed(release, account, *FLAG)
    assert close_outcome(release, account) == "accepted"
    assert_both_removed(release, account, before)


# What a close does, compared with the real socket


def registered(launcher: object, **extra: object) -> bytes:
    return json.dumps({"launcher": launcher, **extra}).encode()


STATES: dict[str, tuple[str, Callable[[Path], bytes | None]]] = {
    "no file": ("manual", lambda good: None),
    "null": ("manual", lambda good: registered(None)),
    "a good launcher": ("accepted", lambda good: registered(str(good))),
    "an empty object": ("refused", lambda good: b"{}"),
    "an extra key": ("refused", lambda good: registered(str(good), other=1)),
    "null and an extra key": ("refused", lambda good: registered(None, other=1)),
    "a relative path": ("refused", lambda good: registered(good.name)),
    "a path with a NUL": ("refused", lambda good: registered(f"{good}\0")),
    "a launcher that is no text": ("refused", lambda good: registered(7)),
    "a missing launcher": ("refused", lambda good: registered(f"{good}-gone")),
    "a folder": ("refused", lambda good: registered(str(good.parent))),
    "not executable": ("refused", lambda good: registered(str(good.parent / "brief.md"))),
    "not UTF-8": ("refused", lambda good: registered(str(good)).replace(b"}", b', "\xff": 1}')),
    # The state above also has an extra key, so it is refused by lenient decoding too; this one is not.
    "not UTF-8, beside a program of the replaced name": ("refused", lambda good: registered(
        str(executable(good.with_name("program\ufffd"), 'echo "program: $*"\n'))).replace(b"\\ufffd", b"\xff")),
    "a byte order mark": ("refused", lambda good: b"\xef\xbb\xbf" + registered(str(good))),
    "not JSON": ("refused", lambda good: b"launcher"),
    "not an object": ("refused", lambda good: b"[]"),
    "a list that is not empty": ("refused", lambda good: b'["launcher"]'),
    "nested too deep": ("refused", lambda good: b"[" * 200000),
}


@pytest.mark.parametrize("folder", ["harness-core", "claude-toolkit"])
@pytest.mark.parametrize("state", STATES)
def test_the_outcome_is_the_sockets(looped: Path, account: Account, local: types.ModuleType, state: str,
                                    folder: str) -> None:
    good = executable(account.folder.parent / "program", 'echo "program: $*"\n')
    write(good.parent / "brief.md", "packet\n")
    expected, contents = STATES[state]
    data = contents(good)
    if data is not None:
        config(account, folder=folder).parent.mkdir(exist_ok=True)
        config(account, folder=folder).write_bytes(data)
    assert close_outcome(looped, account) == expected
    assert local.close_outcome(local.existing_setting(NAME))[0] == expected


@pytest.mark.parametrize("state, expected", [
    ("a dangling link", "refused"), ("a link to a good file", "accepted"), ("a folder at the path", "refused"),
    ("a refused file before a good one", "refused"), ("a null before a good one", "manual"),
])
def test_the_outcome_is_the_sockets_for_links_and_two_files(
    looped: Path, account: Account, local: types.ModuleType, state: str, expected: str
) -> None:
    good = registered(str(executable(account.folder.parent / "program", 'echo "program: $*"\n')))
    path = config(account)
    path.parent.mkdir(exist_ok=True)
    if "link" in state:
        path.symlink_to(account.config / "elsewhere")
        if "good" in state:
            (account.config / "elsewhere").write_bytes(good)
    elif "folder" in state:
        path.mkdir()
    else:
        path.write_bytes(b"{}" if "refused" in state else registered(None))
        write(config(account, folder="claude-toolkit"), good.decode())
    assert close_outcome(looped, account) == expected
    assert local.close_outcome(local.existing_setting(NAME))[0] == expected


def test_a_pipe_at_the_settings_path_is_refused_without_waiting(looped: Path, account: Account) -> None:
    config(account).parent.mkdir(exist_ok=True)
    os.mkfifo(config(account))
    started = time.monotonic()
    assert REFUSED in succeed(looped, account, "--seats")
    assert time.monotonic() - started < 60


def test_a_program_that_cannot_start_is_called_accepted_and_not_verified(looped: Path, account: Account) -> None:
    broken = executable(account.folder.parent / "broken", "")
    broken.write_text("#!/nowhere/interpreter\n", encoding="utf-8")
    write(config(account), registered(str(broken)).decode())
    output = succeed(looped, account, "--seats")
    assert f'a fresh close is handed to "{broken}" (registration accepted, start not verified)\n' in output
    assert " runs " not in output and "will now run" not in output


def test_a_registration_through_a_link_the_run_makes(looped: Path, account: Account) -> None:
    """Known limit: closes refuse until the links exist, run the program, and refuse again after the removal."""
    program = executable(looped / "skills/launch-seat/program", 'echo "linked: $*"\n')
    commit_all(looped, "v1.2.4")
    through = account.claude / "skills/launch-seat/program"
    write(config(account), registered(str(through)).decode())
    before = config(account).read_bytes()
    assert close_outcome(looped, account) == "refused"
    output = succeed(looped, account, "--seats")
    assert f'handed to "{through}"' in output and program.exists()
    assert config(account).read_bytes() == before and not config(account, RECORD).exists()
    assert close(looped, account).stdout.startswith("linked: ")
    output = succeed(looped, account, *REMOVE)
    assert ("Kept, but its launcher went through a link this removal deleted, so it is no usable registration now: "
            f"{config(account)}\n") in output
    assert_removal_words(output, account, REMOVED_LAST, named=config(account))
    assert close_outcome(looped, account) == "refused"


def test_no_word_about_a_cut_link_when_the_kept_registration_still_works(looped: Path, account: Account) -> None:
    program = executable(account.folder.parent / "theirs", "")
    write(config(account), registered(str(program)).decode())
    succeed(looped, account, "--seats")
    assert "went through a link" not in succeed(looped, account, *REMOVE)


# The loop is required


@pytest.mark.parametrize("args", [("--seats",), FLAG])
def test_without_the_loop_nothing_is_installed(release: Path, account: Account, args: tuple) -> None:
    message = refused(release, account, "install_loop_absent", *args)
    assert "bash install.sh --loop" in message
    assert all(str(account.claude / link) in message for link in LOOP_LINKS)


def test_one_loop_link_that_points_elsewhere_refuses_and_is_named(looped: Path, account: Account) -> None:
    link = account.claude / "skills/work"
    link.unlink()
    link.symlink_to(f"{looped}/skills/../skills/work")
    message = refused(looped, account, "install_loop_absent", "--seats")
    assert str(link) in message and str(account.claude / "skills/orchestrate") not in message


# Second run and removal


@pytest.mark.parametrize("args", [("--seats",), FLAG])
def test_a_second_run_changes_nothing_and_removal_restores_the_account(
    looped: Path, account: Account, args: tuple
) -> None:
    before = without_folders(account.listing())
    succeed(looped, account, *args)
    installed = account.listing()
    output = succeed(looped, account, *args)
    assert account.listing() == installed
    assert (now_runs(looped) in output) is (args == FLAG)
    output = succeed(looped, account, *REMOVE)
    assert_removal_words(output, account, REMOVED_LAST)
    assert f"Seats already running keep running, and an installed loop still uses this checkout: {looped}\n" in output
    assert without_folders(account.listing()) == before


def test_plain_seats_keeps_a_registration_the_flag_made(looped: Path, account: Account) -> None:
    succeed(looped, account, *FLAG)
    before = account.listing()
    output = succeed(looped, account, "--seats")
    assert account.listing() == before
    assert "That is this checkout's launcher\n" in output and now_runs(looped) not in output


def test_removal_needs_no_tag_clean_tree_loop_or_unset_config_dir(looped: Path, account: Account) -> None:
    succeed(looped, account, *FLAG)
    for link in LOOP_LINKS:
        (account.claude / link).unlink()
    before = {path for path in entries(account) if "seats-install" not in path and "session-launch" not in path}
    shutil.rmtree(looped / ".git")
    succeed(looped, account, *REMOVE, CLAUDE_CONFIG_DIR="x")
    assert set(entries(account)) == before - set(map(str, seat_links(account)))


def test_a_link_pointed_elsewhere_and_an_edited_registration_are_kept_and_named(
    looped: Path, account: Account
) -> None:
    succeed(looped, account, *FLAG)
    link = seat_links(account)[0]
    link.unlink()
    link.symlink_to(f"{looped}/skills/../skills/launch-seat")
    config(account).write_text('{"launcher": null}\n', encoding="utf-8")
    output = succeed(looped, account, *REMOVE)
    assert link.is_symlink() and config(account).exists() and config(account, RECORD).exists()
    assert not seat_links(account)[1].is_symlink()
    assert f"Kept, ownership not verified: {link}\n" in output
    assert f"Kept, not provably written by this checkout: {config(account)}\n" in output


def test_the_same_bytes_written_before_the_install_are_kept(looped: Path, account: Account) -> None:
    write(config(account), registration(looped).decode())
    output = succeed(looped, account, *FLAG)
    assert f"Registered nothing: a {NAME} was already there\n" in output and now_runs(looped) in output
    assert not config(account, RECORD).exists()
    assert_removal_words(succeed(looped, account, *REMOVE), account, REMOVED_LAST, named=config(account))
    assert config(account).read_bytes() == registration(looped)


def test_a_removal_that_removes_nothing_says_so(looped: Path, account: Account) -> None:
    assert_removal_words(succeed(looped, account, *REMOVE), account, NOTHING_LAST)


def test_another_checkouts_removal_takes_nothing(
    tmp_path: Path, looped: Path, account: Account, skills: tuple[Path, str]
) -> None:
    succeed(looped, account, *FLAG)
    before = account.listing()
    other = add_seats(make_release(tmp_path, skills[1], name="other", tag=None))
    assert_removal_words(succeed(other, account, *REMOVE), account, NOTHING_LAST)
    assert account.listing() == before


# A registration that was there: (contents, outcome, this checkout's launcher, named by a removal)
def alias_of(release: Path) -> Path:
    alias = release.with_name("alias")
    if not alias.is_symlink():
        alias.symlink_to(release)
    return alias


KEPT: dict[str, tuple[Callable[[Path], str], str, bool, bool]] = {
    "other bytes": (lambda r: json.dumps({"launcher": f"{r}/{LAUNCHER}"}, indent=1), "accepted", True, True),
    "through a linked folder": (lambda r: json.dumps({"launcher": f"{alias_of(r)}/{LAUNCHER}"}), "accepted", True, True),
    "with dots": (lambda r: json.dumps({"launcher": f"{r}/skills/../{LAUNCHER}"}), "accepted", True, True),
    "with double slashes": (lambda r: json.dumps({"launcher": f"{r}//scripts//launch-seat.sh"}), "accepted", True, True),
    "another program here, by an alias": (
        lambda r: json.dumps({"launcher": f"{alias_of(r)}/scripts/session-launch.sh"}), "accepted", False, True),
    "a missing program here": (lambda r: json.dumps({"launcher": f"{r}/scripts/gone"}), "refused", False, True),
    "a missing program elsewhere": (lambda r: json.dumps({"launcher": "/nowhere/gone"}), "refused", False, False),
    "a program elsewhere": (lambda r: json.dumps({"launcher": "/bin/sh"}), "accepted", False, False),
    "a relative path": (lambda r: json.dumps({"launcher": LAUNCHER}), "refused", False, False),
    "a NUL": (lambda r: json.dumps({"launcher": f"{r}/scripts/x\0"}), "refused", False, True),
    "null": (lambda r: '{"launcher": null}', "manual", False, False),
    "an extra key": (lambda r: json.dumps({"launcher": f"{r}/{LAUNCHER}", "x": 1}), "refused", False, True),
    "not JSON": (lambda r: "launcher", "refused", False, True),
    "no launcher": (lambda r: "{}", "refused", False, True),
}


@pytest.mark.parametrize("shape, folder", [
    *((shape, "harness-core") for shape in KEPT), ("other bytes", "claude-toolkit"), ("not JSON", "claude-toolkit"),
    ("a link to a file", "harness-core"), ("a dangling link", "harness-core"),
])
def test_a_registration_that_was_there_is_kept_reported_and_never_recorded(
    looped: Path, account: Account, shape: str, folder: str
) -> None:
    path = config(account, folder=folder)
    path.parent.mkdir(exist_ok=True)
    if shape in KEPT:
        contents, outcome, own, named = KEPT[shape]
        path.write_text(contents(looped), encoding="utf-8")
    else:
        path.symlink_to(account.config / "target")
        outcome, own, named = ("refused", False, True) if "dangling" in shape else ("accepted", True, True)
        if own:
            (account.config / "target").write_bytes(registration(looped))
    before = listing(account.config)
    for args in (("--seats",), FLAG):
        output = succeed(looped, account, *args)
        assert listing(account.config) == before
        assert f"Close launcher: {path} is there and was left alone; " in output
        assert {"manual": MANUAL, "refused": REFUSED, "accepted": "a fresh close is handed to "}[outcome] in output
        assert ("That is this checkout's launcher\n" in output) is own
        assert ("That is another program" in output) is (outcome == "accepted" and not own)
        assert ("is not the absolute path of an executable file. To clear the registration, delete by hand: " + str(path) + "\n"
                in output) is ("missing" in shape or shape in ("a relative path", "a NUL"))
        assert (f"Registered nothing: a {NAME} was already there\n" in output) is (args == FLAG)
        assert (now_runs(looped) in output) is (args == FLAG and shape == "a link to a file")
        assert "would refuse" not in output and "will then run it" not in output
    where = path if named else None
    assert_removal_words(succeed(looped, account, *REMOVE), account, REMOVED_LAST, where)
    assert_removal_words(succeed(looped, account, "--loop", "--remove"), account, loop_last(looped), where)
    assert {name: value for name, value in listing(account.config).items() if NAME in name or "target" in name} == {
        name: value for name, value in before.items() if NAME in name or "target" in name}


def test_another_checkouts_record_beside_a_kept_file_is_reported(looped: Path, account: Account) -> None:
    write(config(account), registered("/bin/sh").decode())
    write(config(account, RECORD), json.dumps({"checkout": "/another/checkout", "sha256": "0" * 64}) + "\n")
    output = succeed(looped, account, "--seats")
    assert (f"{config(account)}: the record beside it is not from this checkout: {config(account, RECORD)}. "
            f"To clear the registration, delete by hand: {config(account)} and {config(account, RECORD)}\n") in output


# This checkout's own older form


def older_form(release: Path, account: Account, *, settings: bool) -> None:
    """What a release that wrote other bytes left: its record, with or without its settings file."""
    old = json.dumps({"launcher": f"{release}/{LAUNCHER}"}, indent=1).encode()
    installer = load_installer()
    write(config(account, RECORD), installer.record_bytes(str(release), old).decode())
    if settings:
        config(account).write_bytes(old)


@pytest.mark.parametrize("settings", [True, False])
def test_an_older_form_of_this_checkouts_registration_needs_a_removal_first(
    looped: Path, account: Account, settings: bool
) -> None:
    older_form(looped, account, settings=settings)
    # One seats link is still to be made, so a check after the links would show.
    message = refused(looped, account, "install_launcher_outdated", *FLAG)
    steps = ("run bash install.sh --seats --remove, then bash install.sh --seats --register-close-launcher")
    assert steps in message
    before = listing(account.config)
    output = succeed(looped, account, "--seats")
    assert listing(account.config) == before
    assert "would refuse install_launcher_outdated: " in output and steps in output
    assert "will then run it" not in output and "delete by hand" not in output
    seat_links(account)[0].unlink()
    refused(looped, account, "install_launcher_outdated", *FLAG)
    succeed(looped, account, *REMOVE)
    assert not config(account).exists() and not config(account, RECORD).exists()
    assert now_runs(looped) in succeed(looped, account, *FLAG)
    assert config(account).read_bytes() == registration(looped)


def test_another_checkouts_lone_record_stops_the_flag_and_not_plain_seats(looped: Path, account: Account) -> None:
    record = config(account, RECORD)
    write(record, json.dumps({"checkout": "/another/checkout", "sha256": "0" * 64}) + "\n")
    assert str(record) in refused(looped, account, "install_target_occupied", *FLAG)
    before = record.read_bytes()
    output = succeed(looped, account, "--seats")
    assert record.read_bytes() == before
    assert f"would refuse install_target_occupied; first move away: {record}\n" in output
    assert "will then run it" not in output


# Links without a record


def test_a_matching_link_that_was_there_is_never_recorded_or_removed(looped: Path, account: Account) -> None:
    link = seat_links(account)[1]
    link.symlink_to(f"{looped}/skills/seat-retro")
    for _ in range(2):
        assert f"Already linked: {link}\n" in succeed(looped, account, "--seats")
    assert [row["link"] for row in json.loads(link_record(account).read_bytes())] == [str(seat_links(account)[0])]
    assert f"Kept, ownership not verified: {link}\n" in succeed(looped, account, *REMOVE)
    assert link.is_symlink() and not seat_links(account)[0].is_symlink() and not link_record(account).exists()


@pytest.mark.parametrize("fault", ["missing", "foreign", "link"])
def test_without_a_valid_link_record_removal_keeps_the_links(looped: Path, account: Account, fault: str) -> None:
    succeed(looped, account, "--seats")
    record = link_record(account)
    text = record.read_text(encoding="utf-8")
    record.unlink()
    if fault == "foreign":
        write(record, " " + text)
    elif fault == "link":
        write(account.config / "elsewhere", text)
        record.symlink_to(account.config / "elsewhere")
    if fault != "missing":
        assert str(record) in refused(looped, account, "install_target_occupied", "--seats")
    before = account.listing()
    output = succeed(looped, account, *REMOVE)
    assert account.listing() == before
    assert all(f"Kept, ownership not verified: {link}\n" in output for link in seat_links(account))
    assert_removal_words(output, account, NOTHING_LAST)
    # Its own test of a recorded link, so the step is never a removal that would keep them again.
    message = refused(looped, account, "install_seats_present", "--loop", "--remove")
    assert "delete by hand" in message and SEATS_STEP not in message


# A stop or a failure at each write


def fail_at(monkeypatch: pytest.MonkeyPatch, call: str, number: int) -> None:
    real, seen = getattr(os, call), []

    def fail(*args: object, **kwargs: object) -> object:
        seen.append(1)
        if len(seen) == number:
            raise OSError("no space")
        return real(*args, **kwargs)

    monkeypatch.setattr(os, call, fail)


def stop_or_fail(how: str, release: Path, account: Account, local: types.ModuleType, call: str, number: int) -> None:
    if how == "stop":
        stop_at(release, account, call, number, *FLAG)
        return
    with pytest.MonkeyPatch.context() as patch:
        fail_at(patch, call, number)
        with pytest.raises(SystemExit) as stopped:
            local.main(str(release), *FLAG)
        assert stopped.value.code == 1


@pytest.mark.parametrize("how, call, number", [
    ("stop", "symlink", 1), ("stop", "symlink", 2), ("stop", "link", 1), ("stop", "link", 2),
    ("fail", "link", 1), ("fail", "link", 2),
])
def test_an_install_stopped_at_a_link_or_a_publication_is_finished_by_a_second_run(
    looped: Path, account: Account, local: types.ModuleType, how: str, call: str, number: int
) -> None:
    before = entries(account)
    stop_or_fail(how, looped, account, local, call, number)
    assert not config(account).exists()
    # Between the two writes the record stands alone, never the settings file.
    assert config(account, RECORD).exists() is (call == "link" and number == 2)
    assert now_runs(looped) in succeed(looped, account, *FLAG)
    assert config(account).exists() and config(account, RECORD).exists()
    assert_removal_words(succeed(looped, account, *REMOVE), account, REMOVED_LAST)
    assert entries(account) == before


def test_a_record_alone_is_deleted_by_a_removal(looped: Path, account: Account) -> None:
    before = entries(account)
    stop_at(looped, account, "link", 2, *FLAG)
    assert config(account, RECORD).exists() and not config(account).exists()
    succeed(looped, account, *REMOVE)
    assert entries(account) == before


@pytest.mark.parametrize("folder", ["harness-core", "claude-toolkit"])
def test_a_different_file_that_appears_beside_a_lone_record(looped: Path, account: Account, folder: str) -> None:
    stop_at(looped, account, "link", 2, *FLAG)
    write(config(account, folder=folder), "theirs\n")
    output = succeed(looped, account, *REMOVE)
    assert config(account, folder=folder).read_text(encoding="utf-8") == "theirs\n"
    assert config(account, RECORD).exists() is (folder == "harness-core")
    assert str(config(account, folder=folder)) in output
    assert (f"Kept, not provably written by this checkout: {config(account, RECORD)}\n" in output) is (
        folder == "harness-core")


@pytest.mark.parametrize("how", ["stop", "fail"])
@pytest.mark.parametrize("number", [1, 2])
def test_a_link_whose_record_was_not_written_stays_the_persons_to_delete(
    release: Path, account: Account, how: str, number: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = entries(account)
    succeed(release, account, "--loop")
    monkeypatch.setattr(os, "environ", account.env.copy())
    monkeypatch.chdir(account.folder.parent)
    stop_or_fail(how, release, account, load_installer(), "replace", number)
    link = seat_links(account)[number - 1]
    assert link.is_symlink()
    succeed(release, account, *FLAG)
    assert str(link) not in link_record(account).read_text(encoding="utf-8")
    assert f"Kept, ownership not verified: {link}\n" in succeed(release, account, *REMOVE)
    assert link.is_symlink()
    message = refused(release, account, "install_seats_present", "--loop", "--remove")
    assert str(link) in message and SEATS_STEP not in message
    link.unlink()
    succeed(release, account, *REMOVE)
    succeed(release, account, "--loop", "--remove")
    assert entries(account) == before


@pytest.mark.parametrize("folder, same, moment", [
    ("harness-core", False, "after the record"), ("harness-core", False, "at the settings file"),
    ("harness-core", True, "after the record"), ("harness-core", True, "at the settings file"),
    ("claude-toolkit", False, "after the record"), ("claude-toolkit", True, "after the record"),
])
def test_a_settings_file_that_appears_between_the_two_writes(
    looped: Path, account: Account, local: types.ModuleType, monkeypatch: pytest.MonkeyPatch, folder: str, same: bool,
    moment: str
) -> None:
    theirs, link = registration(looped) if same else b"theirs\n", os.link

    def race(source: str, target: str) -> None:
        if target == str(config(account)):
            assert moment == "at the settings file"
            config(account).write_bytes(theirs)
        link(source, target)
        if target == str(config(account, RECORD)) and moment == "after the record":
            config(account, folder=folder).parent.mkdir(exist_ok=True)
            config(account, folder=folder).write_bytes(theirs)

    monkeypatch.setattr(os, "link", race)
    local.main(str(looped), *FLAG)
    assert config(account, folder=folder).read_bytes() == theirs
    assert config(account, RECORD).exists() is (same and folder == "harness-core")


def test_a_record_that_is_gone_before_it_is_taken_back_is_no_error(
    looped: Path, account: Account, local: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    link, unlink = os.link, os.unlink

    def appear(source: str, target: str) -> None:
        link(source, target)
        if target == str(config(account, RECORD)):
            config(account).write_bytes(b"theirs\n")

    def gone(path: str) -> None:
        unlink(path)
        if path == str(config(account, RECORD)):
            raise FileNotFoundError(path)

    monkeypatch.setattr(os, "link", appear)
    monkeypatch.setattr(os, "unlink", gone)
    local.main(str(looped), *FLAG)
    assert config(account).read_bytes() == b"theirs\n" and not config(account, RECORD).exists()


def test_a_record_someone_replaced_meanwhile_is_not_taken_back(
    looped: Path, account: Account, local: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = os.link

    def appear(source: str, target: str) -> None:
        link(source, target)
        config(account).write_bytes(b"theirs\n")
        config(account, RECORD).write_bytes(b"theirs too\n")

    monkeypatch.setattr(os, "link", appear)
    local.main(str(looped), *FLAG)
    assert config(account, RECORD).read_bytes() == b"theirs too\n"


def test_the_four_stops_part_way_exit_1_and_list_what_was_made(
    looped: Path, account: Account, local: types.ModuleType, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str]
) -> None:
    """A link, the link record, the registration's record, and that record again beside the settings file."""
    first, second = seat_links(account)
    symlink, link = os.symlink, os.link

    def stopped(reason: str, made: list[Path]) -> None:
        with pytest.raises(SystemExit) as end:
            local.main(str(looped), *FLAG)
        errors = capsys.readouterr().err
        assert end.value.code == 1 and errors.startswith("install: stopped part-way: ") and reason in errors
        assert [line for line in errors.splitlines() if " made before that: " in line] == [
            f"install: made before that: {path}" for path in made]

    with monkeypatch.context() as patch:
        def take(target: str, path: str) -> None:
            if path == str(second):
                write(second, "theirs\n")
            symlink(target, path)
        patch.setattr(os, "symlink", take)
        stopped("File exists", [first])
    second.unlink()
    with monkeypatch.context() as patch:
        def foreign(target: str, path: str) -> None:
            symlink(target, path)
            write(link_record(account), "theirs\n")
        patch.setattr(os, "symlink", foreign)
        stopped(f"link record changed at {link_record(account)}", [second])
    link_record(account).unlink()
    record = config(account, RECORD)
    with monkeypatch.context() as patch:
        def before_record(source: str, target: str) -> None:
            if target == str(record):
                write(record, "theirs\n")
            link(source, target)
        patch.setattr(os, "link", before_record)
        stopped(f"another record is at {record}", [])
    record.unlink()
    with monkeypatch.context() as patch:
        def after_settings(source: str, target: str) -> None:
            link(source, target)
            if target == str(config(account)):
                record.write_text("theirs\n", encoding="utf-8")
        patch.setattr(os, "link", after_settings)
        stopped(f"another record is at {record}", [record, config(account)])
    assert record.read_text(encoding="utf-8") == "theirs\n"


@pytest.mark.parametrize("part", ["seats", "loop"])
def test_a_settings_file_that_appears_after_the_look_at_a_lone_record_is_kept(
    looped: Path, account: Account, local: types.ModuleType, part: str, capsys: pytest.CaptureFixture[str]
) -> None:
    names = (NAME, RECORD) if part == "seats" else ("lane-protected-paths.json", "lane-protected-paths.loop-install")
    if part == "seats":
        succeed(looped, account, *FLAG)
    path = config(account, names[0])
    data = path.read_bytes()
    path.unlink()
    present, looks = local.present, []

    def look(entry: str) -> bool:
        found = present(entry)
        if entry == str(path) and not looks:
            looks.append(found)
            path.write_bytes(data)
        return found

    local.present = look
    removed: list[str] = []
    local.remove_settings(str(looped), *names, removed)
    assert looks == [False] and path.read_bytes() == data
    assert removed == [str(config(account, names[1]))]
    assert f"Kept, not provably written by this checkout: {path}\n" in capsys.readouterr().out


# Release refusals


def seats_refusals(release: Path, account: Account, name: str) -> None:
    for args in (("--seats",), FLAG):
        refused(release, account, name, *args)


def test_a_release_without_a_tag_refuses(looped: Path, account: Account) -> None:
    commit_all(looped, None)
    seats_refusals(looped, account, "install_not_a_release")


def test_a_modified_checkout_refuses(looped: Path, account: Account) -> None:
    write(looped / "skills/seat-retro/SKILL.md", "changed\n")
    seats_refusals(looped, account, "install_checkout_modified")


@pytest.mark.parametrize("value", ["", "x"])
def test_a_set_claude_config_dir_refuses(looped: Path, account: Account, value: str) -> None:
    for args in (("--seats",), FLAG):
        message = refused(looped, account, "install_config_dir_set", *args, CLAUDE_CONFIG_DIR=value)
        assert "this install writes to the .claude folder of HOME only; unset it" in message


def test_an_unsafe_checkout_path_refuses(tmp_path: Path, account: Account, skills: tuple[Path, str]) -> None:
    release = add_seats(make_release(tmp_path, skills[1], name="a release", tag=None))
    seats_refusals(release, account, "install_checkout_path_unsafe")


@pytest.mark.parametrize("target", [*SEATS_LINKS, "launcher"])
def test_a_release_without_a_seats_file_refuses(
    tmp_path: Path, account: Account, skills: tuple[Path, str], target: str
) -> None:
    release = add_seats(make_release(tmp_path, skills[1], tag=None), None, launcher=target != "launcher")
    if target != "launcher":
        shutil.rmtree(release / target)
    commit_all(release, "v1.2.3")
    succeed(release, account, "--loop")
    for args in (("--seats",), FLAG):
        message = refused(release, account, "install_not_a_release", *args)
        assert (LAUNCHER if target == "launcher" else target) in message


@pytest.mark.parametrize("at_head", [True, False])
def test_the_launcher_must_be_executable_at_head_and_in_the_checkout(
    tmp_path: Path, account: Account, skills: tuple[Path, str], at_head: bool
) -> None:
    release = add_seats(make_release(tmp_path, skills[1], tag=None), mode=0o755 if at_head else 0o644)
    git(release, "config", "core.fileMode", "false")
    (release / LAUNCHER).chmod(0o644 if at_head else 0o755)
    succeed(release, account, "--loop")
    for args in (("--seats",), FLAG):
        message = refused(release, account, "install_not_a_release", *args)
        assert ("is not an executable regular file" in message) is at_head
        assert ("this release does not hold an executable" in message) is not at_head


def test_a_linked_launcher_is_not_the_releases(
    looped: Path, account: Account, local: types.ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    """A whole run already refuses it as a changed file, so the launcher check is asked on its own."""
    (looped / LAUNCHER).rename(looped / "scripts/elsewhere")
    (looped / LAUNCHER).symlink_to("elsewhere")
    seats_refusals(looped, account, "install_checkout_modified")
    with pytest.raises(SystemExit) as end:
        local.check_launcher(str(looped))
    assert end.value.code == 2
    assert f"{looped}/{LAUNCHER} is not an executable regular file" in capsys.readouterr().err


@pytest.mark.parametrize("args", [("--seats",), FLAG])
def test_an_occupied_link_refuses(looped: Path, account: Account, args: tuple) -> None:
    write(seat_links(account)[0], "theirs\n")
    assert str(seat_links(account)[0]) in refused(looped, account, "install_target_occupied", *args)


def test_a_file_in_place_of_the_configuration_folder_stops_only_the_flag(
    release: Path, account: Account
) -> None:
    # The loop writes harness-core too, so its own settings file stands in the older folder here.
    write(config(account, "lane-protected-paths.json", "claude-toolkit"), "theirs\n")
    write(account.config / "harness-core", "theirs\n")
    succeed(release, account, "--loop")
    assert str(account.config / "harness-core") in refused(release, account, "install_target_occupied", *FLAG)
    output = succeed(release, account, "--seats")
    assert f"would refuse install_target_occupied; first move away: {account.config}/harness-core\n" in output


@pytest.mark.parametrize("args", [("--seats",), FLAG, REMOVE])
def test_a_held_lock_refuses(looped: Path, account: Account, args: tuple) -> None:
    descriptor = os.open(account.claude, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        refused(looped, account, "install_lock_unavailable", *args)
    finally:
        os.close(descriptor)


@pytest.mark.parametrize("args", [
    ("--register-close-launcher",), ("--register-close-launcher", "--seats"), ("--seats", "--loop"),
    ("--loop", "--seats"), ("--seats", "--remove", "--register-close-launcher"), ("--seats", "x"), ("--Seats",),
    ("--seats", "--register"), ("--seats", ""), ("--loop", "--register-close-launcher"), ("x", "--seats"),
])
def test_any_other_argument_list_refuses(looped: Path, account: Account, args: tuple) -> None:
    message = refused(looped, account, "install_usage", *args)
    assert "bash install.sh --seats [--register-close-launcher | --remove]" in message


def test_every_run_ends_the_script_with_the_programs_status(looped: Path, account: Account) -> None:
    for args in (("--seats",), FLAG, REMOVE):
        assert_ended_with(run_install(looped, account, *args), 0, account)
    assert_ended_with(run_install(looped, account, "--seats", CLAUDE_CONFIG_DIR="x"), 2, account)


# The loop stays while the seats are installed


def test_the_loop_cannot_be_removed_before_the_seats(release: Path, account: Account) -> None:
    before = entries(account)
    succeed(release, account, "--loop")
    succeed(release, account, *FLAG)
    message = refused(release, account, "install_seats_present", "--loop", "--remove")
    assert all(str(path) in message for path in [*seat_links(account), config(account)])
    assert message.endswith(f"; {SEATS_STEP}\n")
    assert_both_removed(release, account, before)


@pytest.mark.parametrize("number", [1, 2, 3, 4, 5])
def test_a_stopped_seats_removal_still_keeps_the_loop_until_it_is_finished(
    release: Path, account: Account, number: int
) -> None:
    before = entries(account)
    succeed(release, account, "--loop")
    succeed(release, account, *FLAG)
    stop_at(release, account, "unlink", number, *REMOVE)
    if number == 5:
        # Only the links' record is left, and nothing of the seats is in place.
        succeed(release, account, "--loop", "--remove")
        assert set(entries(account)) - set(before) == {str(link_record(account))}
        succeed(release, account, *REMOVE)
        assert entries(account) == before
        return
    assert not config(account).exists() or number == 1
    assert SEATS_STEP in refused(release, account, "install_seats_present", "--loop", "--remove")
    assert_both_removed(release, account, before)


def test_a_link_without_a_record_is_named_with_the_step_by_hand(looped: Path, account: Account) -> None:
    link = seat_links(account)[0]
    link.symlink_to(f"{looped}/skills/launch-seat")
    message = refused(looped, account, "install_seats_present", "--loop", "--remove")
    assert message.endswith(
        f": {link}; delete by hand what is named here, then run bash install.sh --loop --remove again\n")
    link.unlink()
    succeed(looped, account, "--loop", "--remove")


def test_a_recorded_link_beside_an_unrecorded_one_takes_two_steps(looped: Path, account: Account) -> None:
    kept, recorded = seat_links(account)
    kept.symlink_to(f"{looped}/skills/launch-seat")
    succeed(looped, account, "--seats")
    message = refused(looped, account, "install_seats_present", "--loop", "--remove")
    assert str(kept) in message and str(recorded) in message and message.endswith(f"; {SEATS_STEP}\n")
    succeed(looped, account, *REMOVE)
    assert kept.is_symlink() and not recorded.is_symlink()
    message = refused(looped, account, "install_seats_present", "--loop", "--remove")
    assert "delete by hand" in message and SEATS_STEP not in message
    kept.unlink()
    succeed(looped, account, "--loop", "--remove")


def test_the_registration_alone_keeps_the_loop(looped: Path, account: Account) -> None:
    succeed(looped, account, *FLAG)
    for link in seat_links(account):
        link.unlink()
    message = refused(looped, account, "install_seats_present", "--loop", "--remove")
    assert str(config(account)) in message and SEATS_STEP in message
    succeed(looped, account, *REMOVE)
    succeed(looped, account, "--loop", "--remove")


def test_a_link_to_a_file_with_the_same_bytes_is_no_registration_of_ours(looped: Path, account: Account) -> None:
    succeed(looped, account, *FLAG)
    config(account).rename(account.config / "elsewhere")
    config(account).symlink_to(account.config / "elsewhere")
    for link in seat_links(account):
        link.unlink()
    output = succeed(looped, account, "--loop", "--remove")
    assert_removal_words(output, account, loop_last(looped), named=config(account))


def test_a_removal_under_another_configuration_folder_says_where_it_looked(looped: Path, account: Account) -> None:
    other = account.config / "other"
    succeed(looped, account, *FLAG, XDG_CONFIG_HOME=str(other))
    assert_removal_words(succeed(looped, account, *REMOVE), account, REMOVED_LAST)
    refused(looped, account, "install_seats_present", "--loop", "--remove", XDG_CONFIG_HOME=str(other))
    assert_removal_words(succeed(looped, account, "--loop", "--remove"), account, loop_last(looped))
    assert (other / "harness-core" / NAME).exists()


# cmux


def test_a_process_that_cmux_leaves_behind_does_not_hide_its_answer(looped: Path, account: Account) -> None:
    with_cmux(account, "sleep 20 &\necho 'cmux 0.65.2'\n")
    started = time.monotonic()
    assert 'cmux --version answers "cmux 0.65.2"\n' in succeed(looped, account, "--seats")
    assert time.monotonic() - started < 18


def test_a_cmux_that_never_answers_is_reported(looped: Path, account: Account) -> None:
    with_cmux(account, "exec sleep 60\n")
    started = time.monotonic()
    assert "cmux --version gave no answer in 5 seconds\n" in succeed(looped, account, "--seats")
    assert time.monotonic() - started < 40


@pytest.mark.parametrize("body, report", [
    ("echo wrong >&2; exit 3\n", 'cmux --version failed with status 3: "wrong"'),
    ("cat; printf 'v\\377\\n'\n", 'cmux --version answers "v\\ufffd"'),
])
def test_a_cmux_that_fails_or_answers_no_text_is_reported(
    looped: Path, account: Account, body: str, report: str
) -> None:
    with_cmux(account, body)
    assert report + "\n" in succeed(looped, account, "--seats")


def test_a_missing_cmux_or_one_that_cannot_start_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installer = load_installer()
    monkeypatch.setenv("PATH", str(tmp_path))
    assert installer.cmux_report() == "cmux was not found on PATH; launching a seat needs it"
    executable(tmp_path / "cmux", "").write_text("#!/nowhere/interpreter\n", encoding="utf-8")
    assert installer.cmux_report().startswith("cmux --version could not be run: ")


# The launcher names the cards of its own checkout


def card(name: str) -> str:
    return f"{os.path.realpath(ROOT)}/{CARDS}/{name}"


def launch_by(tmp_path: Path, way: str) -> Path:
    """The real launcher, called by its own path, through a linked folder, or through a folder of links."""
    if way == "its path":
        return ROOT / LAUNCHER
    if way == "a linked folder":
        (tmp_path / "linked").symlink_to(ROOT / "scripts")
        return tmp_path / "linked/launch-seat.sh"
    folder = tmp_path / "outside/scripts"
    folder.mkdir(parents=True)
    (folder.parent / "skills").symlink_to(ROOT / "skills")
    (folder.parent / "launchd-kit").symlink_to(ROOT / "launchd-kit")
    for entry in (ROOT / "scripts").iterdir():
        # The launcher refuses these two when they are links.
        if entry.name in ("seat-log.sh", "seat-ping.sh"):
            shutil.copy2(entry, folder / entry.name)
        else:
            (folder / entry.name).symlink_to(entry)
    return folder / "launch-seat.sh"


@pytest.fixture
def seat() -> DirectorFixture:
    fixture = DirectorFixture()
    # The seat works in another repository, where no card of this one is.
    write(fixture.cwd / "README.md", "another repository\n")
    commit_all(fixture.cwd, None)
    yield fixture
    fixture.close()


@pytest.mark.parametrize("way", ["its path", "a linked folder", "a folder of links"])
@pytest.mark.parametrize("kind, name", [
    ("CHART", "chart.md"), ("ROLL", "roll.md"), ("MERGE", "merge-sweep.md"), ("DIRECTOR", "director.md"),
    ("unattended DIRECTOR", "director.md"), ("continuation", "roll.md"),
])
def test_the_pointer_names_a_card_that_exists(
    tmp_path: Path, seat: DirectorFixture, kind: str, name: str, way: str
) -> None:
    options: dict = {"claude": True, "launcher": launch_by(tmp_path, way), "env_overrides": {
        "HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": str(tmp_path / "config")}}
    if kind == "DIRECTOR":
        options["mode"] = "attended"
    elif kind == "unattended DIRECTOR":
        options.update(mode="unattended", mandate=seat.mandate())
    elif kind == "continuation":
        seat.seed_launch("roll-1", "ROLL", pid=7001)
        seat.packet("roll-1", "# packet\n## § 0 Rules\nSTART\n## § 6 Open elections\nNONE\n")
    done = seat.run(kind=kind.split()[-1], **options)
    assert done.returncode == 0, done.stderr
    pointer = kickoff_pointer(done.stdout)
    assert pointer.split("Seat card: ")[1].split(" ")[0] == card(name) and Path(card(name)).is_file()
    if kind == "continuation":
        assert pointer.endswith(f" After packet final: {card('roll-retire.md')}.")
        assert Path(card("roll-retire.md")).is_file()


@pytest.mark.parametrize("way", ["its path", "a linked folder", "a folder of links"])
def test_the_wrap_file_of_a_roll_seat_names_a_card_that_exists(tmp_path: Path, way: str) -> None:
    (tmp_path / "seat").mkdir()
    done, scratch = SeatFixture(tmp_path / "seat").watch(
        "claude-opus-5-5", 300000, kind="ROLL", script=launch_by(tmp_path, way))
    assert done.returncode == 0, done.stderr
    assert (scratch / "WRAP").read_text(encoding="utf-8").splitlines()[-1] == (
        f"read {card('roll-wrap.md')} § Stop rules")
    assert Path(card("roll-wrap.md")).is_file()
