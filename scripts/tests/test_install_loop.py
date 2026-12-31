"""install.sh --loop: link the loop from a checkout of a tagged release, and take it away.

Every case builds its own tagged repository, account (HOME and XDG_CONFIG_HOME)
and stand-in for the pinned skills repository, which git's insteadOf setting puts
in place of the public address. No case uses the network: in an account git may
use the file protocol only, whatever the account's configuration says.

The builders below (make_account, make_skills, make_release, run_install, listing,
load_installer) are module-level so that another part's install tests can import
them.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "skills" / "_lib"))
sys.path.insert(0, str(ROOT / "scripts"))
import lane_engine_identity  # noqa: E402
import overrides  # noqa: E402

REPOSITORY = "example/skills"
SKILLS_TAG = "v9.0.0"
SETTINGS = "lane-protected-paths.json"
RECORD = "lane-protected-paths.loop-install"
CLOSE_REVIEWER = "agents/close-escalation-reviewer.md"
LOOP_LINKS = {
    "skills/chart-wave": "skills/chart-wave",
    "skills/orchestrate": "skills/orchestrate",
    "skills/work": "skills/work",
    "skills/session-handoff": "skills/session-handoff",
    "agents/contract-lint.md": "agents/contract-lint.md",
    "agents/reviewer.md": ".skills-upstream/agents/reviewer.md",
    CLOSE_REVIEWER: CLOSE_REVIEWER,
}
# The one seats file the loop reads, as data.
PASSIVE_SEATS_FILE = "skills/orchestrate/design-triggers.d/seats.json"
IDENTITY = {
    "GIT_AUTHOR_NAME": "Tester", "GIT_AUTHOR_EMAIL": "tester@example.com",
    "GIT_COMMITTER_NAME": "Tester", "GIT_COMMITTER_EMAIL": "tester@example.com",
}


class Account:
    """A clean account: its folders and the environment its commands run in."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder / "home"
        self.config = folder / "config"
        self.folder.mkdir(parents=True)
        self.config.mkdir()
        self.claude = self.folder / ".claude"
        self.links = self.claude / ".loop-install-links.json"
        self.settings = self.config / "harness-core" / SETTINGS
        self.record = self.config / "harness-core" / RECORD
        self.old_settings = self.config / "claude-toolkit" / SETTINGS
        kept = {
            name: value for name, value in os.environ.items()
            if not name.startswith("GIT_") and name not in ("CLAUDE_CONFIG_DIR", "SKILLS_UPSTREAM_DIR")
        }
        self.env = {**kept, **IDENTITY, "HOME": str(self.folder), "XDG_CONFIG_HOME": str(self.config),
                    "GIT_CONFIG_NOSYSTEM": "1", "PYTHONDONTWRITEBYTECODE": "1",
                    # Git refuses any other protocol before it looks up a host, also when a case or a
                    # broken installer drops the redirect that make_skills writes.
                    "GIT_ALLOW_PROTOCOL": "file"}

    def listing(self) -> dict[str, str]:
        entries = listing(self.folder)
        # Taking the lock may create the directory even on a refusal.
        if entries.get(str(self.claude)) == "folder":
            del entries[str(self.claude)]
        return {**entries, **listing(self.config)}


def make_account(tmp_path: Path) -> Account:
    return Account(Path(os.path.realpath(tmp_path)) / "account")


def git(folder: Path, *args: str) -> str:
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(IDENTITY, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    done = subprocess.run(["git", *args], cwd=folder, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def commit_all(folder: Path, tag: str | None) -> str:
    """Commit every file in folder, a new repository if it is not one yet; the commit's id."""
    if not (folder / ".git").exists():
        git(folder, "init", "-q", "-b", "main")
    git(folder, "add", "-A", "-f")
    git(folder, "commit", "-q", "--allow-empty", "-m", "release")
    if tag:
        git(folder, "tag", tag)
    return git(folder, "rev-parse", "HEAD")


def make_skills(tmp_path: Path, account: Account) -> tuple[Path, str]:
    """The stand-in skills repository, reached by its public address in this account."""
    folder = Path(os.path.realpath(tmp_path)) / "skills-repository"
    write(folder / "skills/review/review_phase.py", "PHASE = 1\n")
    write(folder / "agents/reviewer.md", "---\nname: reviewer\n---\n")
    commit = commit_all(folder, SKILLS_TAG)
    write(account.folder / ".gitconfig",
          f'[url "file://{folder}"]\n\tinsteadOf = https://github.com/{REPOSITORY}.git\n')
    return folder, commit


def pin_text(sha: str, tag: str = SKILLS_TAG) -> str:
    return f"# The pinned skills tree.\nrepo={REPOSITORY}\ntag={tag}\nsha={sha}\n"


def make_release(tmp_path: Path, skills_commit: str, *, name: str = "release", tag: str | None = "v1.2.3",
                 leave_out: str | None = None) -> Path:
    """A small tagged checkout that holds install.sh and the files the loop's links target."""
    folder = Path(os.path.realpath(tmp_path)) / name
    folder.mkdir()
    shutil.copy2(ROOT / "install.sh", folder / "install.sh")
    for target in LOOP_LINKS.values():
        if target.startswith(".skills-upstream/") or target == leave_out:
            continue
        write(folder / (target if target.endswith(".md") else target + "/SKILL.md"), f"{target}\n")
    write(folder / "scripts/check-lanes-core.py", "raise SystemExit(0)\n")
    write(folder / "skills-upstream.pin", pin_text(skills_commit))
    commit_all(folder, tag)
    return folder


def run_install(release: Path, account: Account, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(release / "install.sh"), *args], cwd=account.folder,
                          env={**account.env, **env}, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=120)


def listing(folder: Path) -> dict[str, str]:
    """Every entry under folder: a link's text, a file's digest, or 'folder'."""
    entries = {}
    for parent, folders, files in os.walk(folder):
        for name in folders + files:
            path = Path(parent, name)
            if path.is_symlink():
                entries[str(path)] = "-> " + os.readlink(path)
            elif path.is_dir():
                entries[str(path)] = "folder"
            else:
                entries[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entries


def without_folders(entries: dict[str, str]) -> dict[str, str]:
    return {path: value for path, value in entries.items() if value != "folder"}


def installer_source() -> str:
    """The Python program install.sh runs for an argument that starts with '-'."""
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    return text.split("<<'PY_LINKS'\n", 1)[1].split("\nPY_LINKS\n", 1)[0]


def load_installer() -> types.ModuleType:
    module = types.ModuleType("installer")
    exec(compile(installer_source(), "install.sh", "exec"), module.__dict__)
    return module


def stop_at(release: Path, account: Account, call: str, number: int, *args: str) -> None:
    """Run the installer and end its process, as a kill does, at the number-th os.<call>."""
    program = (
        "import os, sys\n"
        "source, call, number = sys.stdin.read(), sys.argv[1], int(sys.argv[2])\n"
        "real, seen = getattr(os, call), []\n"
        "def stop(*a, **k):\n"
        "    seen.append(1)\n"
        "    if len(seen) == number:\n"
        "        os._exit(9)\n"
        "    return real(*a, **k)\n"
        "setattr(os, call, stop)\n"
        "sys.argv = ['-', *sys.argv[3:]]\n"
        "exec(compile(source, 'install.sh', 'exec'), {'__name__': '__main__'})\n"
    )
    done = subprocess.run([sys.executable, "-c", program, call, str(number), str(release), *args],
                          input=installer_source(), cwd=account.folder, env=account.env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 9, done.stderr


def protected_paths(tree: Path, account: Account) -> list[str]:
    """What the lane launcher in tree reads as its protected paths in this account."""
    done = subprocess.run(
        [sys.executable, "-c", "import json, sys; sys.path.insert(0, sys.argv[1]); import claude_lane;"
         " print(json.dumps(claude_lane.protected_edit_paths()))", str(tree / "scripts")],
        env=account.env, cwd=account.folder, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.fixture
def account(tmp_path: Path) -> Account:
    return make_account(tmp_path)


@pytest.fixture
def skills(tmp_path: Path, account: Account) -> tuple[Path, str]:
    return make_skills(tmp_path, account)


@pytest.fixture
def release(tmp_path: Path, skills: tuple[Path, str]) -> Path:
    return make_release(tmp_path, skills[1])


def installed(release: Path, account: Account) -> None:
    done = run_install(release, account, "--loop")
    assert done.returncode == 0, done.stderr


def assert_refused(done: subprocess.CompletedProcess[str], name: str) -> None:
    assert (done.returncode, done.stderr.split(": ")[:2]) == (2, ["install", name]), (
        f"wanted {name}, got exit {done.returncode}: {done.stderr or done.stdout}")


# Install


def test_install_adds_the_seven_links_and_the_settings_and_nothing_else(release: Path, account: Account) -> None:
    before = without_folders(account.listing())
    done = run_install(release, account, "--loop")
    assert done.returncode == 0, done.stderr
    after = without_folders(account.listing())
    assert {path: after[path] for path in before} == before
    added = {path: value for path, value in after.items() if path not in before}
    data = account.settings.read_bytes()
    links = {str(account.claude / link): f"-> {release}/{target}" for link, target in LOOP_LINKS.items()}
    assert {path: value for path, value in added.items() if value.startswith("-> ")} == links
    assert set(added) - set(links) == {str(account.settings), str(account.record), str(account.links)}
    assert json.loads(account.links.read_bytes()) == [
        {"link": str(account.claude / link), "target": str(release / target)} for link, target in LOOP_LINKS.items()]
    assert all((account.claude / link).exists() for link in LOOP_LINKS)
    assert json.loads(data) == {"schema": "lane-protected-paths/v1", "deny_edit": [str(release)]}
    assert json.loads(account.record.read_bytes()) == {
        "checkout": str(release), "sha256": hashlib.sha256(data).hexdigest()}
    assert "v1.2.3" in done.stdout and git(release, "rev-parse", "HEAD") in done.stdout


def test_no_link_targets_a_seats_file_or_folder() -> None:
    parts = json.loads((ROOT / "layers.json").read_text(encoding="utf-8"))["parts"]

    def part_of(path: str) -> str | None:
        keys = [key for key in parts if path == key or path.startswith(key + "/")]
        return parts[max(keys, key=len)] if keys else None

    assert part_of("skills/launch-seat") == "seats"
    assert [target for _, target in load_installer().LINKS["loop"] if part_of(target) == "seats"] == []


@pytest.mark.parametrize("registered", [False, True])
def test_install_leaves_the_close_launcher_alone_and_says_whether_one_is_there(
    release: Path, account: Account, registered: bool
) -> None:
    launcher = account.config / "harness-core" / "session-launch.json"
    if registered:
        write(launcher, "{}\n")
    done = run_install(release, account, "--loop")
    assert done.returncode == 0, done.stderr
    assert (f"Close launcher: {launcher} is there" in done.stdout) is registered
    assert ("Close launcher: none registered" in done.stdout) is not registered
    line = next(line for line in done.stdout.splitlines() if line.startswith("Close launcher: "))
    assert line.endswith("; a fresh close refuses, because the file is no usable registration" if registered
                         else "; a fresh close prints the manual command")
    assert launcher.exists() is registered


# Second run, update, remove


def test_a_second_run_changes_nothing(release: Path, account: Account) -> None:
    installed(release, account)
    before = account.listing()
    # The pinned tree is already there, so the second run needs no fetch either.
    (account.folder / ".gitconfig").write_text("", encoding="utf-8")
    before[str(account.folder / ".gitconfig")] = hashlib.sha256(b"").hexdigest()
    installed(release, account)
    assert account.listing() == before


def test_a_run_by_another_name_of_the_checkout_writes_the_same_links(release: Path, account: Account) -> None:
    # On a file system that folds case the other name is already there; elsewhere it is a link.
    alias = release.with_name("RELEASE")
    if not alias.exists():
        alias.symlink_to(release)
    installed(alias, account)
    assert os.readlink(account.claude / "skills/work") == f"{release}/skills/work"
    assert json.loads(account.settings.read_bytes())["deny_edit"] == [str(release)]


def test_an_update_refetches_the_tree_when_the_pin_moved(
    release: Path, account: Account, skills: tuple[Path, str]
) -> None:
    installed(release, account)
    before = account.listing()
    write(skills[0] / "agents/reviewer.md", "new text\n")
    commit = commit_all(skills[0], "v9.1.0")
    write(release / "skills-upstream.pin", pin_text(commit, "v9.1.0"))
    commit_all(release, "v1.3.0")
    installed(release, account)
    assert git(release / ".skills-upstream", "rev-parse", "HEAD") == commit
    assert (account.claude / "agents/reviewer.md").read_text(encoding="utf-8") == "new text\n"
    assert account.listing() == before


@pytest.mark.parametrize("needed", ["agents/reviewer.md", "skills/review/review_phase.py"])
@pytest.mark.parametrize("fault", ["absent", "symlink"])
def test_bad_update_preserves_the_active_reviewer(
    release: Path, account: Account, skills: tuple[Path, str], needed: str, fault: str
) -> None:
    installed(release, account)
    reviewer = account.claude / "agents/reviewer.md"
    original = reviewer.read_bytes()
    path = skills[0] / needed
    path.unlink()
    if fault == "symlink":
        write(skills[0] / "other", "not the reviewer\n")
        path.symlink_to(skills[0] / "other")
    commit = commit_all(skills[0], "v9.1.0")
    write(release / "skills-upstream.pin", pin_text(commit, "v9.1.0"))
    commit_all(release, "v1.3.0")
    done = run_install(release, account, "--loop")
    assert_refused(done, "install_upstream_tree_unusable")
    assert needed in done.stderr
    assert git(release / ".skills-upstream", "rev-parse", "HEAD") == skills[1], "bad pin moved HEAD"
    assert reviewer.read_bytes() == original


def test_remove_restores_the_account(release: Path, account: Account) -> None:
    before = account.listing()
    installed(release, account)
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert without_folders(account.listing()) == without_folders(before)
    assert release.is_dir() and str(release) in done.stdout


def test_remove_needs_no_tag_clean_tree_or_network(release: Path, account: Account) -> None:
    before = account.listing()
    installed(release, account)
    shutil.rmtree(release / ".git")
    shutil.rmtree(release / ".skills-upstream")
    (release / "skills-upstream.pin").unlink()
    done = run_install(release, account, "--loop", "--remove", CLAUDE_CONFIG_DIR="x", SKILLS_UPSTREAM_DIR="x")
    assert done.returncode == 0, done.stderr
    assert without_folders(account.listing()) == without_folders(before)


def test_remove_keeps_and_names_a_link_that_points_elsewhere(release: Path, account: Account) -> None:
    installed(release, account)
    link = account.claude / "skills/work"
    link.unlink()
    # The same folder by another text: the link no longer matches the record.
    link.symlink_to(f"{release}/skills/../skills/work")
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert link.is_symlink(), "removed a link with different target text"
    assert f"Kept, ownership not verified: {link}" in done.stdout, "missing ownership warning"
    assert os.listdir(account.claude / "skills") == ["work"]


def test_remove_keeps_and_names_an_edited_settings_file(release: Path, account: Account) -> None:
    installed(release, account)
    account.settings.write_text('{"schema": "lane-protected-paths/v1", "deny_edit": []}\n', encoding="utf-8")
    edited = account.settings.read_bytes()
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert account.settings.read_bytes() == edited
    assert f"Kept, not provably written by this checkout: {account.settings}" in done.stdout


def test_remove_keeps_a_settings_file_with_the_same_bytes_that_was_there_before(
    release: Path, account: Account
) -> None:
    installed(release, account)
    same = account.settings.read_bytes()
    assert run_install(release, account, "--loop", "--remove").returncode == 0
    account.settings.write_bytes(same)
    installed(release, account)
    assert not account.record.exists()
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert account.settings.read_bytes() == same
    assert f"Kept, not provably written by this checkout: {account.settings}" in done.stdout


@pytest.mark.parametrize("near_miss", ["other checkout", "extra space", "extra line", "upper case", "link"])
def test_remove_keeps_a_settings_file_whose_record_is_not_exactly_this_checkouts(
    release: Path, account: Account, near_miss: str
) -> None:
    installed(release, account)
    text = account.record.read_text(encoding="utf-8")
    sha = json.loads(text)["sha256"]
    changed = {
        "other checkout": text.replace(str(release), str(release) + "2"),
        "extra space": text.replace('": "', '":  "'),
        "extra line": text + "\n",
        "upper case": text.replace(sha, sha.upper()),
        "link": text,
    }[near_miss]
    account.record.unlink()
    if near_miss == "link":
        write(account.config / "record", changed)
        account.record.symlink_to(account.config / "record")
    else:
        assert changed != text
        account.record.write_text(changed, encoding="utf-8")
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert account.settings.exists() and account.record.exists()
    assert str(account.settings) in done.stdout and str(account.record) in done.stdout


def test_another_checkouts_remove_deletes_nothing(
    tmp_path: Path, release: Path, account: Account, skills: tuple[Path, str]
) -> None:
    installed(release, account)
    before = account.listing()
    other = make_release(tmp_path, skills[1], name="other")
    done = run_install(other, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert account.listing() == before
    assert account.links.exists() and str(account.claude / "skills/work") in done.stdout


def test_mixed_record_retains_other_checkout_and_replaces_recreated_entry(
    tmp_path: Path, release: Path, account: Account, skills: tuple[Path, str]
) -> None:
    installed(release, account)
    other = make_release(tmp_path, skills[1], name="other")
    work = account.claude / "skills/work"
    work.unlink()
    work.symlink_to(other / "skills/work")
    rows = json.loads(account.links.read_bytes())
    for row in rows:
        if row["link"] == str(work):
            row["target"] = str(other / "skills/work")
    write(account.links, json.dumps(rows) + "\n")
    assert run_install(release, account, "--loop", "--remove").returncode == 0
    assert json.loads(account.links.read_bytes()) == [{"link": str(work), "target": str(other / "skills/work")}]
    assert work.is_symlink()
    work.unlink()
    installed(release, account)
    assert run_install(release, account, "--loop", "--remove").returncode == 0
    assert not work.is_symlink() and not account.links.exists()


def test_preexisting_matching_link_is_not_adopted(release: Path, account: Account) -> None:
    link = account.claude / "skills/work"
    link.parent.mkdir(parents=True)
    link.symlink_to(release / "skills/work")
    before = without_folders(account.listing())
    installed(release, account)
    installed(release, account)
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert link.is_symlink(), "removed a pre-existing matching link"
    assert str(link) in done.stdout and without_folders(account.listing()) == before


def test_unwritable_record_leaves_a_named_unowned_link(release: Path, account: Account) -> None:
    (account.claude / "skills").mkdir(parents=True)
    (account.claude / "agents").mkdir()
    account.claude.chmod(0o555)
    try:
        done = run_install(release, account, "--loop")
    finally:
        account.claude.chmod(0o755)
    link = account.claude / "skills/chart-wave"
    assert done.returncode == 1, "did not stop on record write failure"
    assert str(link) in done.stderr and link.is_symlink()
    assert not account.links.exists() and not account.settings.exists()
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert link.is_symlink(), "removed a link after its record write failed"
    assert str(link) in done.stdout


def test_deleted_record_keeps_all_links(release: Path, account: Account) -> None:
    installed(release, account)
    account.links.unlink()
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert all((account.claude / link).is_symlink() for link in LOOP_LINKS), "removed links without a record"
    assert str(account.links) in done.stdout and all(str(account.claude / link) in done.stdout for link in LOOP_LINKS)
    assert not account.settings.exists()


@pytest.mark.parametrize("fault", ["foreign", "duplicate", "extra space", "wrong target", "missing key", "symlink"])
def test_foreign_record_is_never_used_or_overwritten(release: Path, account: Account, fault: str) -> None:
    link = account.claude / "skills/work"
    link.parent.mkdir(parents=True)
    link.symlink_to(release / "skills/work")
    entry = {"link": str(link), "target": str(release / "skills/work")}
    valid = json.dumps([entry]) + "\n"
    text = {
        "foreign": "theirs\n", "duplicate": json.dumps([entry, entry]) + "\n",
        "extra space": " " + valid, "wrong target": valid.replace(str(release / "skills/work"), str(release / "other")),
        "missing key": json.dumps([{"link": str(link)}]) + "\n", "symlink": valid,
    }[fault]
    if fault == "symlink":
        write(account.config / "other", text)
        account.links.symlink_to(account.config / "other")
    else:
        write(account.links, text)
    before = account.listing()
    done = run_install(release, account, "--loop")
    assert_refused(done, "install_target_occupied")
    assert str(account.links) in done.stderr and not (release / ".skills-upstream").exists()
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert str(account.links) in done.stdout and str(link) in done.stdout
    assert account.listing() == before, "foreign record changed or authorized removal"


# A stop at each write, and two writers


def test_a_publication_stopped_before_the_hard_link_leaves_no_settings_file(
    release: Path, account: Account
) -> None:
    stop_at(release, account, "link", 1, "--loop")
    assert not account.settings.exists() and not account.record.exists()
    installed(release, account)
    assert account.settings.exists() and account.record.exists()


def test_a_stop_between_the_two_writes_leaves_a_settings_file_that_remove_keeps(
    release: Path, account: Account
) -> None:
    stop_at(release, account, "link", 2, "--loop")
    assert account.settings.exists() and not account.record.exists()
    installed(release, account)
    assert not account.record.exists()
    assert run_install(release, account, "--loop", "--remove").returncode == 0
    assert account.settings.exists() and not list((account.claude / "skills").iterdir())


@pytest.mark.parametrize("number", [1, 4, 7])
def test_an_install_stopped_among_its_links_is_finished_by_a_second_run(
    release: Path, account: Account, number: int
) -> None:
    stop_at(release, account, "symlink", number, "--loop")
    assert not account.settings.exists()
    installed(release, account)
    assert all((account.claude / link).exists() for link in LOOP_LINKS)
    assert account.record.exists()


def test_interrupted_record_update_preserves_only_previous_ownership(release: Path, account: Account) -> None:
    stop_at(release, account, "replace", 2, "--loop")
    installed(release, account)
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert [link for link in LOOP_LINKS if (account.claude / link).is_symlink()] == ["skills/orchestrate"]
    assert "skills/orchestrate" in done.stdout and not account.links.exists()


@pytest.mark.parametrize("number", [1, 5, 8, 9, 10])
def test_a_stopped_remove_is_finished_by_a_second_run(release: Path, account: Account, number: int) -> None:
    before = account.listing()
    installed(release, account)
    stop_at(release, account, "unlink", number, "--loop", "--remove")
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert without_folders(account.listing()) == without_folders(before)


def install_beside_their_entries(release: Path, account: Account) -> tuple[Path, dict[str, str]]:
    """Install next to a skill, a link of the loop's own text and a config file the installer did not write."""
    link = account.claude / "skills/work"
    link.parent.mkdir(parents=True)
    link.symlink_to(release / "skills/work")
    write(account.claude / "skills/theirs/SKILL.md", "theirs\n")
    write(account.settings.with_name("theirs.json"), "theirs\n")
    theirs = without_folders(account.listing())
    installed(release, account)
    return link, theirs


def removed_lines(done: subprocess.CompletedProcess[str]) -> list[str]:
    return [line.removeprefix("Removed: ") for line in done.stdout.splitlines() if line.startswith("Removed: ")]


@pytest.mark.parametrize("deleted", [3, 6])
def test_a_remove_cut_before_the_link_record_is_written_is_finished_by_a_second_run(
    release: Path, account: Account, deleted: int
) -> None:
    kept, theirs = install_beside_their_entries(release, account)
    ours = [str(account.claude / link) for link in LOOP_LINKS if account.claude / link != kept]
    record = account.links.read_bytes()
    stop_at(release, account, "unlink", deleted + 1, "--loop", "--remove")
    assert [path for path in ours if os.path.islink(path)] == ours[deleted:]
    assert account.links.read_bytes() == record
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert not account.links.exists(), "the second run left the link record"
    assert without_folders(account.listing()) == theirs
    assert removed_lines(done) == [
        *ours[deleted:], str(account.links), str(account.settings), str(account.record)]
    assert f"Kept, ownership not verified: {kept}\n" in done.stdout


def test_a_remove_cut_between_the_settings_file_and_its_record_is_finished_by_a_second_run(
    release: Path, account: Account
) -> None:
    kept, theirs = install_beside_their_entries(release, account)
    # Six links, the link record and the settings file are deleted before the settings record.
    stop_at(release, account, "unlink", 9, "--loop", "--remove")
    assert not account.links.exists() and not account.settings.exists() and account.record.exists()
    # A settings file in the older folder is not the installer's.
    write(account.old_settings, "theirs\n")
    theirs[str(account.old_settings)] = hashlib.sha256(b"theirs\n").hexdigest()
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert not account.record.exists(), "the second run left the settings record"
    assert without_folders(account.listing()) == theirs
    assert removed_lines(done) == [str(account.record)]
    assert f"Kept, ownership not verified: {kept}\n" in done.stdout
    assert f"Kept, not provably written by this checkout: {account.old_settings}\n" in done.stdout


@pytest.mark.parametrize("record_there", [True, False])
@pytest.mark.parametrize("stopped", [True, False])
def test_remove_deletes_a_settings_file_written_again_only_while_its_record_is_there(
    release: Path, account: Account, stopped: bool, record_there: bool
) -> None:
    installed(release, account)
    same = account.settings.read_bytes()
    if stopped:
        # Seven links, the link record and the settings file are deleted before the settings record.
        stop_at(release, account, "unlink", 10, "--loop", "--remove")
        assert not account.links.exists()
    else:
        account.settings.unlink()
    assert not account.settings.exists() and account.record.exists()
    if not record_there:
        account.record.unlink()
    account.settings.write_bytes(same)
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert not account.record.exists(), "removal left the settings record"
    assert account.settings.exists() is not record_there


@pytest.mark.parametrize("remove", [False, True])
def test_held_lock_refuses_both_commands(release: Path, account: Account, remove: bool) -> None:
    if remove:
        installed(release, account)
    else:
        account.claude.mkdir()
    before = account.listing()
    fd = os.open(account.claude, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        args = ("--loop", "--remove") if remove else ("--loop",)
        done = run_install(release, account, *args, XDG_CONFIG_HOME=str(account.config / "other"))
        assert_refused(done, "install_lock_unavailable")
        assert account.listing() == before
        assert (release / ".skills-upstream").exists() is remove
    finally:
        os.close(fd)


def test_publish_never_replaces_an_entry_that_appeared_after_the_checks(tmp_path: Path) -> None:
    installer = load_installer()
    path = tmp_path / "settings.json"
    path.write_bytes(b"theirs")
    assert installer.publish(str(path), b"ours") is False
    assert path.read_bytes() == b"theirs" and os.listdir(tmp_path) == ["settings.json"]


@pytest.fixture
def local_installer(account: Account, monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    installer = load_installer()
    monkeypatch.setattr(os, "environ", account.env.copy())
    monkeypatch.chdir(account.folder)
    return installer


def test_a_link_that_appeared_after_the_checks_stops_the_install_and_lists_what_was_made(
    release: Path, account: Account, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    local_installer: types.ModuleType
) -> None:
    theirs = account.claude / "skills/orchestrate"
    symlink = os.symlink

    def race(target: str, path: str) -> None:
        if path == str(theirs):
            write(theirs, "theirs\n")
        symlink(target, path)

    monkeypatch.setattr(os, "symlink", race)
    with pytest.raises(SystemExit) as stopped:
        local_installer.main(str(release), "--loop")
    assert stopped.value.code == 1
    assert theirs.read_text(encoding="utf-8") == "theirs\n"
    errors = capsys.readouterr().err
    assert f"install: made before that: {account.claude / 'skills/chart-wave'}\n" in errors
    assert "resolve the error before retrying" in errors, "retry advice ignores the conflict"
    assert_refused(run_install(release, account, "--loop"), "install_target_occupied")
    assert run_install(release, account, "--loop", "--remove").returncode == 0
    assert theirs.read_text(encoding="utf-8") == "theirs\n"
    assert not (account.claude / "skills/chart-wave").is_symlink()


def test_matching_link_that_wins_the_race_is_not_recorded(
    release: Path, account: Account, monkeypatch: pytest.MonkeyPatch, local_installer: types.ModuleType
) -> None:
    symlink = os.symlink
    winner = account.claude / "skills/work"

    def race(target: str, path: str) -> None:
        if path == str(winner):
            symlink(target, path)
        symlink(target, path)

    monkeypatch.setattr(os, "symlink", race)
    local_installer.main(str(release), "--loop")
    done = run_install(release, account, "--loop", "--remove")
    assert done.returncode == 0, done.stderr
    assert winner.is_symlink(), "adopted the concurrent writer's link"
    assert str(winner) in done.stdout and not account.links.exists()


def test_foreign_record_appearing_during_link_creation_stops_publication(
    release: Path, account: Account, monkeypatch: pytest.MonkeyPatch, local_installer: types.ModuleType
) -> None:
    symlink = os.symlink

    def race(target: str, path: str) -> None:
        symlink(target, path)
        write(account.links, "theirs\n")

    monkeypatch.setattr(os, "symlink", race)
    with pytest.raises(SystemExit) as stopped:
        local_installer.main(str(release), "--loop")
    assert stopped.value.code == 1 and account.links.read_bytes() == b"theirs\n"
    assert not account.settings.exists()


def test_another_record_that_appeared_after_the_checks_stops_the_install(
    release: Path, account: Account, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    installer = load_installer()
    monkeypatch.setenv("HOME", str(account.folder))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(account.config))
    write(account.record, "theirs\n")
    with pytest.raises(SystemExit) as stopped:
        installer.finish(
            lambda made: installer.publish_settings(str(release), SETTINGS, RECORD, b"ours", made), [], "made")
    assert stopped.value.code == 1
    assert account.record.read_text(encoding="utf-8") == "theirs\n"
    errors = capsys.readouterr().err
    assert f"another record is at {account.record}" in errors
    assert f"install: made before that: {account.settings}\n" in errors


# The end of a linked run


def assert_ended_with(done: subprocess.CompletedProcess[str], status: int, account: Account) -> None:
    """The script ended with the program's status and the folder copy did not run after it."""
    assert done.returncode == status, done.stderr or done.stdout
    assert "Uninstall: delete only this folder" not in done.stdout
    assert "usage: bash install.sh DEST" not in done.stderr
    assert not (account.folder / "--loop").exists()


def test_a_finished_run_ends_the_script_and_never_reaches_the_folder_copy(release: Path, account: Account) -> None:
    assert_ended_with(run_install(release, account, "--loop"), 0, account)
    assert_ended_with(run_install(release, account, "--loop", "--remove"), 0, account)


def test_a_refused_or_stopped_run_ends_the_script_with_the_programs_status(release: Path, account: Account) -> None:
    assert_ended_with(run_install(release, account, "--loop", CLAUDE_CONFIG_DIR="x"), 2, account)
    account.claude.mkdir()
    account.claude.chmod(0o555)
    try:
        done = run_install(release, account, "--loop")
    finally:
        account.claude.chmod(0o755)
    assert_ended_with(done, 1, account)
    assert "install: stopped part-way: " in done.stderr


# Refusals


@pytest.mark.parametrize("args", [
    ("--loop", "extra"), ("--remove",), ("--remove", "--loop"), ("--loop", "--loop"),
    ("--loop", "--remove", "--remove"), ("--Loop",), ("--loop=1",), ("-h",), ("folder", "--loop"), ("--loop", ""),
])
def test_an_unknown_or_extra_argument_refuses(release: Path, account: Account, args: tuple[str, ...]) -> None:
    before = account.listing()
    assert_refused(run_install(release, account, *args), "install_usage")
    assert account.listing() == before


@pytest.mark.parametrize("value", ["", "x"])
@pytest.mark.parametrize("variable, name", [
    ("CLAUDE_CONFIG_DIR", "install_config_dir_set"),
    ("SKILLS_UPSTREAM_DIR", "install_upstream_override_set"),
])
def test_a_set_override_refuses(release: Path, account: Account, variable: str, name: str, value: str) -> None:
    before = account.listing()
    assert_refused(run_install(release, account, "--loop", **{variable: value}), name)
    assert account.listing() == before


@pytest.mark.parametrize("tag", [None, "v1.2", "1.2.3", "v1.2.3-rc1", "v01.2.3", "xv1.2.3", "a/v1.2.3"])
def test_a_commit_without_a_release_tag_refuses(
    tmp_path: Path, account: Account, skills: tuple[Path, str], tag: str | None
) -> None:
    folder = make_release(tmp_path, skills[1], tag=tag)
    before = account.listing()
    assert_refused(run_install(folder, account, "--loop"), "install_not_a_release")
    assert account.listing() == before


def test_a_commit_after_the_release_refuses(release: Path, account: Account) -> None:
    commit_all(release, None)
    before = account.listing()
    assert_refused(run_install(release, account, "--loop"), "install_not_a_release")
    assert account.listing() == before


@pytest.mark.parametrize("shape", ["no repository", "folder in a repository", "a needed file is missing"])
def test_a_folder_that_is_not_a_release_checkout_refuses(
    tmp_path: Path, account: Account, skills: tuple[Path, str], shape: str
) -> None:
    if shape == "a needed file is missing":
        folder = make_release(tmp_path, skills[1], leave_out=CLOSE_REVIEWER)
    else:
        folder = make_release(tmp_path, skills[1])
        shutil.rmtree(folder / ".git")
        if shape == "folder in a repository":
            commit_all(folder.parent, "v1.2.3")
    before = account.listing()
    done = run_install(folder, account, "--loop")
    assert_refused(done, "install_not_a_release")
    assert ("is not the top of a git work tree" in done.stderr) is (shape != "a needed file is missing"), done.stderr
    assert account.listing() == before


@pytest.mark.parametrize("change", ["edited", "staged", "assume-unchanged", "skip-worktree"])
def test_a_modified_checkout_refuses(release: Path, account: Account, change: str) -> None:
    write(release / "skills/work/SKILL.md", "changed\n")
    if change == "staged":
        git(release, "add", "skills/work/SKILL.md")
    elif change != "edited":
        git(release, "update-index", "--" + change, "skills/work/SKILL.md")
    before = account.listing()
    assert_refused(run_install(release, account, "--loop"), "install_checkout_modified")
    assert account.listing() == before


def test_the_environment_cannot_name_another_repository(
    tmp_path: Path, release: Path, account: Account, skills: tuple[Path, str]
) -> None:
    write(release / "skills/work/SKILL.md", "changed\n")
    clean = make_release(tmp_path, skills[1], name="clean")
    done = run_install(release, account, "--loop", GIT_DIR=str(clean / ".git"), GIT_WORK_TREE=str(clean))
    assert_refused(done, "install_checkout_modified")


def test_a_checkout_path_outside_the_grammar_refuses(
    tmp_path: Path, account: Account, skills: tuple[Path, str]
) -> None:
    folder = make_release(tmp_path, skills[1], name="a release")
    before = account.listing()
    assert_refused(run_install(folder, account, "--loop"), "install_checkout_path_unsafe")
    assert account.listing() == before


@pytest.mark.parametrize("path", [
    "/a", "/a/b-c_d.e", "/a/.b", "/a b", "/a/", "//a", "a", "~/a", "/a/../b", "/a/./b", "/a+b", "/\u00e9", "/a\n", "/",
])
def test_the_path_grammar_is_the_settings_readers(path: str) -> None:
    assert load_installer().path_is_safe(path) is lane_engine_identity.valid_edit_root(path)


@pytest.mark.parametrize("fault", [
    "missing", "link", "no repo", "two tags", "short sha", "upper sha", "three-part repo", "option tag", "space",
])
def test_a_malformed_pin_refuses(release: Path, account: Account, skills: tuple[Path, str], fault: str) -> None:
    pin = release / "skills-upstream.pin"
    text = pin_text(skills[1])
    changed = {
        "missing": "", "link": text,
        "no repo": text.replace("repo=", "repository="),
        "two tags": text + f"tag={SKILLS_TAG}\n",
        "short sha": text.replace(skills[1], skills[1][:39]),
        "upper sha": text.replace(skills[1], "A" * 40),
        "three-part repo": text.replace(REPOSITORY, REPOSITORY + "/x"),
        "option tag": text.replace("tag=", "tag=-"),
        "space": text.replace("tag=", "tag= "),
    }[fault]
    pin.unlink()
    if fault == "link":
        write(release / "pin.txt", changed)
        pin.symlink_to("pin.txt")
    elif fault != "missing":
        pin.write_text(changed, encoding="utf-8")
    commit_all(release, "v1.2.4")
    before = account.listing()
    assert_refused(run_install(release, account, "--loop"), "install_upstream_pin_invalid")
    assert account.listing() == before


def test_the_pin_in_this_repository_names_the_commit_the_adapter_fixture_records() -> None:
    recorded = (ROOT / "scripts/tests/fixtures/review-adapter-pinned/PIN_SHA").read_text(encoding="utf-8")
    pin = load_installer().read_pin(str(ROOT))
    assert pin["sha"] == recorded.strip()
    # Only the three keys: the longer file of the same name elsewhere also lists what its installer links.
    text = (ROOT / "skills-upstream.pin").read_text(encoding="utf-8")
    assert text == "".join(f"{key}={pin[key]}\n" for key in ("repo", "tag", "sha"))


def test_occupied_targets_refuse_and_are_all_named(release: Path, account: Account) -> None:
    write(account.claude / "agents/reviewer.md", "theirs\n")
    (account.claude / "skills").mkdir()
    (account.claude / "skills/work").symlink_to("nowhere")
    write(account.record, "{}\n")
    before = account.listing()
    done = run_install(release, account, "--loop")
    assert_refused(done, "install_target_occupied")
    named = [account.claude / "agents/reviewer.md", account.claude / "skills/work", account.record]
    assert all(str(path) in done.stderr for path in named)
    assert str(account.claude / "skills/orchestrate") not in done.stderr
    assert account.listing() == before
    assert not (release / ".skills-upstream").exists()


@pytest.mark.parametrize("parent", ["home/.claude", "home/.claude/skills", "config/harness-core"])
def test_a_parent_that_is_not_a_folder_refuses(release: Path, account: Account, parent: str) -> None:
    blocked = account.folder.parent / parent
    write(blocked, "theirs\n")
    before = account.listing()
    done = run_install(release, account, "--loop")
    assert_refused(done, "install_lock_unavailable" if parent == "home/.claude" else "install_target_occupied")
    assert str(blocked) in done.stderr
    assert account.listing() == before


def test_a_failed_fetch_refuses_and_the_next_run_goes_on(release: Path, account: Account) -> None:
    config = account.folder / ".gitconfig"
    works = config.read_text(encoding="utf-8")
    config.write_text(works.replace("skills-repository", "nowhere"), encoding="utf-8")
    before = account.listing()
    assert_refused(run_install(release, account, "--loop"), "install_upstream_fetch_failed")
    assert account.listing() == before
    config.write_text(works, encoding="utf-8")
    installed(release, account)


def test_a_skills_tree_that_cannot_be_created_refuses(release: Path, account: Account) -> None:
    before = account.listing()
    release.chmod(0o555)
    try:
        done = run_install(release, account, "--loop")
    finally:
        release.chmod(0o755)
    assert_refused(done, "install_upstream_fetch_failed")
    assert f"could not create {release}/.skills-upstream" in done.stderr
    assert account.listing() == before


def test_a_tag_that_names_another_commit_refuses_before_the_checkout(
    release: Path, account: Account, skills: tuple[Path, str]
) -> None:
    installed(release, account)
    assert run_install(release, account, "--loop", "--remove").returncode == 0
    write(skills[0] / "agents/reviewer.md", "moved\n")
    commit_all(skills[0], "v9.1.0")
    write(release / "skills-upstream.pin", pin_text("0" * 40, "v9.1.0"))
    commit_all(release, "v1.3.0")
    before = account.listing()
    assert_refused(run_install(release, account, "--loop"), "install_upstream_fetch_failed")
    assert account.listing() == before
    assert git(release / ".skills-upstream", "rev-parse", "HEAD") == skills[1]


@pytest.mark.parametrize("shape", ["link", "file", "plain folder", "modified", "hidden change"])
def test_an_unusable_skills_tree_refuses(
    tmp_path: Path, release: Path, account: Account, shape: str
) -> None:
    installed(release, account)
    assert run_install(release, account, "--loop", "--remove").returncode == 0
    tree = release / ".skills-upstream"
    if shape == "link":
        tree.rename(tmp_path / "moved")
        tree.symlink_to(tmp_path / "moved")
    elif shape == "file":
        shutil.rmtree(tree)
        tree.write_text("x\n", encoding="utf-8")
    elif shape == "plain folder":
        shutil.rmtree(tree / ".git")
    else:
        write(tree / "agents/reviewer.md", "changed\n")
        if shape == "hidden change":
            git(tree, "update-index", "--assume-unchanged", "agents/reviewer.md")
    before = account.listing()
    assert_refused(run_install(release, account, "--loop"), "install_upstream_tree_unusable")
    assert account.listing() == before


def moved_pin(release: Path, account: Account, skills: tuple[Path, str]) -> str:
    """An installed and removed loop whose release now pins a commit with one more file."""
    installed(release, account)
    assert run_install(release, account, "--loop", "--remove").returncode == 0
    write(skills[0] / "added.md", "added\n")
    commit = commit_all(skills[0], "v9.1.0")
    write(release / "skills-upstream.pin", pin_text(commit, "v9.1.0"))
    commit_all(release, "v1.3.0")
    return commit


@pytest.mark.parametrize("ignored", [False, True])
def test_a_skills_tree_that_cannot_be_checked_out_refuses(
    release: Path, account: Account, skills: tuple[Path, str], ignored: bool
) -> None:
    moved_pin(release, account, skills)
    tree = release / ".skills-upstream"
    write(tree / "added.md", "theirs\n")
    if ignored:
        write(tree / ".git/info/exclude", "/added.md\n")
        git(tree, "check-ignore", "added.md")
    before = account.listing()
    done = run_install(release, account, "--loop")
    assert (tree / "added.md").read_bytes() == b"theirs\n", "checkout overwrote an untracked file"
    assert git(tree, "rev-parse", "HEAD") == skills[1]
    assert_refused(done, "install_upstream_tree_unusable")
    assert "cannot be checked out" in done.stderr
    assert account.listing() == before


def test_a_skills_tree_that_is_not_at_the_pin_after_the_fetch_refuses(
    release: Path, account: Account, skills: tuple[Path, str], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str]
) -> None:
    commit = moved_pin(release, account, skills)
    installer = load_installer()
    monkeypatch.setattr(installer, "fetch_upstream", lambda tree, pin: None)
    with pytest.raises(SystemExit) as stopped:
        installer.ensure_upstream(str(release), {"sha": commit})
    assert stopped.value.code == 2
    errors = capsys.readouterr().err
    assert errors.startswith("install: install_upstream_tree_unusable: ") and f"is not at {commit}" in errors


@pytest.mark.parametrize("needed", ["skills/review/review_phase.py", "agents/reviewer.md"])
def test_a_skills_tree_without_a_needed_file_refuses(
    tmp_path: Path, account: Account, skills: tuple[Path, str], needed: str
) -> None:
    (skills[0] / needed).unlink()
    commit = commit_all(skills[0], None)
    git(skills[0], "tag", "-f", SKILLS_TAG)
    folder = make_release(tmp_path, commit)
    before = account.listing()
    assert_refused(run_install(folder, account, "--loop"), "install_upstream_tree_unusable")
    assert account.listing() == before


# The settings file


@pytest.mark.parametrize("folder", ["harness-core", "claude-toolkit"])
@pytest.mark.parametrize("shape", ["file", "dangling link"])
def test_an_existing_settings_file_is_kept_and_gets_no_record(
    release: Path, account: Account, folder: str, shape: str
) -> None:
    path = account.config / folder / SETTINGS
    path.parent.mkdir()
    if shape == "file":
        path.write_text("theirs\n", encoding="utf-8")
    else:
        path.symlink_to("nowhere")
    before = listing(account.config)
    for args in (("--loop",), ("--loop", "--remove")):
        done = run_install(release, account, *args)
        assert done.returncode == 0, done.stderr
        assert str(path) in done.stdout
        assert listing(account.config) == before


def test_the_lane_launcher_accepts_the_settings_file(release: Path, account: Account) -> None:
    installed(release, account)
    assert str(release) in protected_paths(ROOT, account)


@pytest.mark.parametrize("base", [None, "", "relative", "absolute"])
def test_the_settings_folder_is_the_readers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base: str | None
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if base is None:
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path) if base == "absolute" else base)
    installer = load_installer()
    assert installer.config_paths(SETTINGS) == [
        str(overrides.toolkit_config_dir() / SETTINGS), str(overrides.previous_toolkit_config_dir() / SETTINGS)]
    for folder in reversed(installer.config_paths(SETTINGS)):
        write(Path(folder), "x\n")
        assert installer.existing_setting(SETTINGS) == str(overrides.toolkit_override_path(SETTINGS)) == folder


# The loop without the seats files


def run_python(tree: Path, account: Account, code: str) -> str:
    done = subprocess.run([sys.executable, "-c", code, str(tree)], cwd=account.folder, env=account.env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def lane_dry_run(tmp_path: Path, tree: Path, account: Account) -> dict:
    """The settings the tree's launcher renders for a build lane, from its dry run."""
    repo, scratch, tools = tmp_path / "work", tmp_path / "scratch", tmp_path / "bin"
    write(repo / "README", "x\n")
    head = commit_all(repo, None)
    git(repo, "config", "user.name", "Tester")
    git(repo, "config", "user.email", "tester@example.com")
    git(repo, "worktree", "add", "-q", "-b", "lane", str(tmp_path / "lane"))
    handback = scratch / "handback/ROW-r1"
    write(handback / "brief.md", "build\n")
    write(scratch / "dispatch/ROW.base", head + "\n")
    write(tools / "claude", "#!/bin/sh\nexit 1\n")
    (tools / "claude").chmod(0o755)
    done = subprocess.run(
        ["bash", str(tree / "scripts/claude-lane.sh"), "--dry-run", "--kind", "build", str(tmp_path / "lane"),
         str(handback), str(handback / "brief.md"), "claude-sonnet-5-5", str(scratch / "results/ROW.json")],
        env={**account.env, "PATH": f"{tools}{os.pathsep}{account.env['PATH']}"}, cwd=account.folder,
        capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.JSONDecoder().raw_decode(done.stdout.split("DRY-RUN settings\n", 1)[1].lstrip())[0]


def test_the_loop_works_in_a_release_without_the_seats_files(
    tmp_path: Path, account: Account, skills: tuple[Path, str]
) -> None:
    tmp_path = Path(os.path.realpath(tmp_path))
    tree = tmp_path / "release"
    git(ROOT, "checkout-index", "--all", f"--prefix={tree}/")
    parts = json.loads((tree / "layers.json").read_text(encoding="utf-8"))["parts"]
    removed = 0
    for path in sorted(tree.rglob("*")):
        name = path.relative_to(tree).as_posix()
        keys = [key for key in parts if name == key or name.startswith(key + "/")]
        if path.is_dir() or not keys or parts[max(keys, key=len)] != "seats" or name == PASSIVE_SEATS_FILE:
            continue
        path.unlink()
        removed += 1
    assert removed > 50 and not (tree / "scripts/launch-seat.sh").exists()
    write(tree / "skills-upstream.pin", pin_text(skills[1]))
    commit_all(tree, "v1.2.3")
    installed(tree, account)

    denied = lane_dry_run(tmp_path, tree, account)["permissions"]["deny"]
    assert any(re.fullmatch(rf"Edit\(/?{re.escape(str(tree))}/\*\*\)", rule) for rule in denied), denied
    run_python(tree, account, "import sys; sys.path.insert(0, sys.argv[1] + '/skills/orchestrate'); import design_block")
    # Loading it checks that every part with files in the tree has its guard patterns file.
    run_python(tree, account, "import sys; sys.path.insert(0, sys.argv[1] + '/scripts'); import review_receipts")
    review = run_python(
        tree, account,
        "import importlib.machinery as m, importlib.util as u, sys; from pathlib import Path\n"
        "scripts = Path(sys.argv[1], 'scripts'); sys.path.insert(0, str(scripts))\n"
        "spec = u.spec_from_loader('review', m.SourceFileLoader('review', str(scripts / 'review')))\n"
        "review = u.module_from_spec(spec); sys.modules['review'] = review; spec.loader.exec_module(review)\n"
        "print(review.review_adapter(scripts), *review.resolve_claude_reviewer_agent(), sep='\\n')")
    assert review.splitlines() == [
        f"{tree}/.skills-upstream/skills/review/review_phase.py", "reviewer", str(account.claude / "agents/reviewer.md")]
    assert run_python(
        tree, account, "import sys; sys.path.insert(0, sys.argv[1] + '/skills/_lib'); import review_gate_loader\n"
        "print(review_gate_loader.load_review_gate().__name__)") == "review_gate"
    write(tmp_path / "body.md", "One row.\n")
    filed = subprocess.run(
        ["bash", str(tree / "scripts/row-item.sh"), "file", "ROW1", "--title", "A row", "--body-file",
         str(tmp_path / "body.md"), "--size", "S", "--merge-class", "MC-1", "--new", "--harness", "test",
         "--agent", "tester", "--db", str(tmp_path / "ledger.db")],
        cwd=account.folder, env=account.env, capture_output=True, text=True, timeout=120)
    assert filed.returncode == 0, filed.stderr


# The copy into a folder


def test_the_folder_mode_still_copies_and_still_refuses_an_occupied_folder(
    tmp_path: Path, release: Path, account: Account
) -> None:
    for path in release.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            path.chmod(0o644)
    folder = Path(os.path.realpath(tmp_path)) / "copy"
    before = account.listing()
    done = run_install(release, account, str(folder))
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"Installed: {folder}\nUninstall: delete only this folder: {folder}\n"
    assert {name.removeprefix(str(folder)) for name in listing(folder)} == {
        name.removeprefix(str(release)) for name in listing(release)
        if "/.git/" not in name and not name.endswith("/.git")}
    again = run_install(release, account, str(folder))
    assert (again.returncode, again.stderr) == (2, "install: destination already exists\n")
    none = run_install(release, account)
    assert (none.returncode, none.stderr) == (2, "install: usage: bash install.sh DEST\n")
    assert account.listing() == before
