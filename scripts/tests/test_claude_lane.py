"""scripts/claude-lane.sh: the one Claude lane launcher renders its own sandbox."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "scripts" / "claude-lane.sh"
BASH = shutil.which("bash") or "/bin/bash"
GIT = shutil.which("git") or "/usr/bin/git"
MODEL = "claude-sonnet-5-5"
GIT_CONFIG_READS = ["~" + "/.gitconfig", "~" + "/.config/git/config", "~" + "/.config/git/ignore",
                    "~" + "/.config/git/attributes"]
# The identity the fixture repo stores in its own config, so the worktree's
# config chain carries it whatever HOME the launcher runs under.
IDENTITY = {"user.name": "Lane Tester", "user.email": "lane@example.com"}
GIT_IDENTITY_VARS = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
# A seat whose environment already names another identity. The worktree's
# configured identity must win over every one of these.
SEAT_IDENTITY_ENV = {
    "GIT_AUTHOR_NAME": "Seat",
    "GIT_AUTHOR_EMAIL": "seat@example.com",
    "GIT_COMMITTER_NAME": "Seat",
    "GIT_COMMITTER_EMAIL": "seat@example.com",
}
# Config git reads from the environment ahead of every file: a developer's
# values here would reach the launcher whatever HOME it runs under.
GIT_CONFIG_ENV_VARS = ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS")
GIT_CONFIG_ENV_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")


@pytest.fixture(autouse=True)
def _fixture_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fixture HOME for every test, so none reads the machine's own git config."""
    monkeypatch.setenv("HOME", os.path.realpath(tmp_path_factory.mktemp("home")))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    dropped = ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", *GIT_CONFIG_ENV_VARS)
    for name in list(os.environ):
        if name in dropped or name.startswith(GIT_CONFIG_ENV_PREFIXES):
            monkeypatch.delenv(name)


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        [GIT, *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
    ).stdout


def _no_gitconfig_env(home: Path) -> dict[str, str | None]:
    """An environment under which git finds no global, system or environment config at all.

    A None value asks Lane.run to drop that variable from the subprocess
    environment, so the developer's GIT_CONFIG_COUNT/KEY_n/VALUE_n and
    GIT_CONFIG_PARAMETERS never reach the launcher.
    """
    home.mkdir()
    env: dict[str, str | None] = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    for name in os.environ:
        if name in GIT_CONFIG_ENV_VARS or name.startswith(GIT_CONFIG_ENV_PREFIXES):
            env[name] = None
    return env


class Lane:
    """A throwaway repo, one linked worktree, a lane scratch and a stub claude."""

    def __init__(self, tmp: Path, wt_name: str = "wt") -> None:
        tmp = Path(os.path.realpath(tmp))
        self.tmp = tmp
        self.user_home = Path(os.environ["HOME"])
        self.repo = tmp / "repo"
        self.repo.mkdir()
        _git("init", "-q", "-b", "main", cwd=self.repo)
        (self.repo / "README").write_text("x\n", encoding="utf-8")
        _git("add", "README", cwd=self.repo)
        for key, value in IDENTITY.items():
            _git("config", key, value, cwd=self.repo)
        _git("commit", "-q", "-m", "init", cwd=self.repo)
        self.wt = tmp / wt_name
        _git("worktree", "add", "-q", "-b", "lane", str(self.wt), cwd=self.repo)
        self.git_common = Path(os.path.realpath(self.repo / ".git"))
        self.scratch = tmp / "scratch"
        self.handback = self.scratch / "handback" / "R7-r2"
        self.handback.mkdir(parents=True)
        # The row's gate base record, as scripts/roll-dispatch.sh writes it before
        # a build lane's brief; a build lane refuses without it.
        self.head = subprocess.run(
            [GIT, "rev-parse", "HEAD"], cwd=self.wt, check=True, capture_output=True, text=True
        ).stdout.strip()
        self.base_record = self.scratch / "dispatch" / "R7.base"
        self.base_record.parent.mkdir()
        self.base_record.write_text(self.head + "\n", encoding="ascii")
        self.brief = self.handback / "brief.md"
        self.brief.write_text("write ok\n", encoding="utf-8")
        self.result = self.scratch / "results" / "R7-build-r2.json"
        self.settings = self.scratch / "lane-settings" / "R7-r2.json"
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.record = tmp / "claude-record.txt"
        self.set_stub_exit(0)
        self.config = tmp / "config"
        self.protected = self.config / "harness-core" / "lane-protected-paths.json"
        self.protected.parent.mkdir(parents=True)
        self.protected.write_text(json.dumps({"schema": "lane-protected-paths/v1", "deny_edit": ["~" + "/.omp"]}))

    def set_stub_exit(self, code: int) -> None:
        """A claude that records its cwd, argv and git identity environment, then exits."""
        lines = [
            "#!/bin/sh",
            'printf "cwd=%s\\n" "$PWD" > ' + str(self.record),
            'for a in "$@"; do printf "arg=%s\\n" "$a" >> ' + str(self.record) + "; done",
            *('printf "env=%s=%%s\\n" "$%s" >> %s' % (name, name, self.record) for name in GIT_IDENTITY_VARS),
            'printf \'{"result":"ok"}\\n\'',
            "exit %d" % code,
        ]
        self._write_stub(lines)

    def set_stub_commit(self, repo: Path) -> None:
        """A claude that commits in `repo` and records the commit's author and committer."""
        lines = [
            "#!/bin/sh",
            "git -C %s commit -q --allow-empty -m lane > %s 2>&1" % (repo, self.record),
            "git -C %s log -1 --format='author=%%an <%%ae>%%ncommitter=%%cn <%%ce>' >> %s 2>&1" % (repo, self.record),
            'printf \'{"result":"ok"}\\n\'',
            "exit 0",
        ]
        self._write_stub(lines)

    def _write_stub(self, lines: list[str]) -> None:
        stub = self.bin / "claude"
        stub.write_text("\n".join(lines) + "\n", encoding="utf-8")
        stub.chmod(0o755)

    def args(self, **over: str) -> list[str]:
        values = {
            "worktree": str(self.wt),
            "handback": str(self.handback),
            "brief": str(self.brief),
            "model": MODEL,
            "result": str(self.result),
        }
        values.update(over)
        return [values[k] for k in ("worktree", "handback", "brief", "model", "result")]

    def run(
        self,
        args: list[str],
        *,
        path: str | None = None,
        cwd: Path | None = None,
        env: dict[str, str | None] | None = None,
    ):
        base = {**os.environ, "XDG_CONFIG_HOME": str(self.config),
                "PATH": path if path is not None else "%s%s%s" % (self.bin, os.pathsep, os.environ.get("PATH", ""))}
        for name, value in (env or {}).items():
            if value is None:
                base.pop(name, None)
            else:
                base[name] = value
        return subprocess.run(
            [BASH, str(LAUNCHER), *args],
            cwd=str(cwd or self.tmp),
            env=base,
            text=True,
            capture_output=True,
            timeout=60,
        )


# The lane scratch folders a build lane may not write, in rendered order.
BUILD_DENIED = ("dispatch", "results", "lane-settings", "locks")


def _build_deny_rules(lane: Lane) -> list[str]:
    """What follows the protected paths in a build lane's deny rules."""
    return [*["Edit(/%s/**)" % (lane.scratch / name) for name in BUILD_DENIED],
            "Agent", "Bash(git push:*)", "Bash(gh:*)"]


def _settings_block(stdout: str) -> dict:
    marker = "DRY-RUN settings\n"
    assert marker in stdout, stdout
    return json.loads(stdout.split(marker, 1)[1])


def _assert_refused(lane: Lane, result, token: str) -> None:
    assert result.returncode == 2, (result.returncode, result.stderr)
    assert result.stderr.splitlines()[0] == token, result.stderr
    assert not lane.record.exists(), "claude was launched after a refusal"
    assert not lane.result.parent.exists() or not any(lane.result.parent.glob("*.done")), "a refusal wrote a done file"


# --- rendering ---------------------------------------------------------------


# The identity lines are deterministic across HOMEs because the fixture stores
# the identity in the repo's own config, not in a global file.
def test_dry_run_is_deterministic_and_reads_no_env_or_cwd(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    first = lane.run(["--dry-run", *lane.args()])
    assert first.returncode == 0, first.stderr
    other_home = tmp_path / "other-home"
    other_home.mkdir()
    second = lane.run(
        ["--dry-run", *lane.args()],
        cwd=lane.wt,
        env={"HOME": str(other_home), "ROLL_SCRATCH": str(tmp_path), "TMPDIR": str(other_home)},
    )
    assert second.returncode == 0, second.stderr
    assert first.stdout == second.stdout


def test_writable_roots_are_exactly_the_worktree_git_dir_and_handback(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    result = lane.run(["--dry-run", *lane.args()])
    assert result.returncode == 0, result.stderr
    settings = _settings_block(result.stdout)
    roots = {str(lane.wt), str(lane.git_common), str(lane.handback)}
    assert settings["sandbox"] == {
        "enabled": True,
        "failIfUnavailable": True,
        "autoAllowBashIfSandboxed": True,
        "allowUnsandboxedCommands": False,
        "filesystem": {
            "denyRead": ["~/"],
            "allowRead": [str(lane.wt), str(lane.git_common), str(lane.handback), *GIT_CONFIG_READS],
            "denyWrite": [str(lane.scratch / name) for name in BUILD_DENIED],
        },
        "network": {
            "allowedDomains": [],
            "deniedDomains": ["github.com", "*.github.com"],
            "strictAllowlist": True,
        },
    }
    perms = settings["permissions"]
    assert perms["defaultMode"] == "acceptEdits"
    assert perms["blockReadsOutsideWorkingDirectories"] is True
    assert perms["additionalDirectories"] == [str(lane.git_common), str(lane.handback)]
    edit_allows = {rule[len("Edit(/") : -len("/**)")] for rule in perms["allow"] if rule.startswith("Edit(")}
    assert edit_allows == roots
    assert len(perms["allow"]) == 3
    assert perms["deny"] == [
        "Edit(~" + "/.claude/**)", "Edit(~" + "/.omp/**)",
        *["Edit(/%s/**)" % (lane.config / name) for name in ("harness-core", "claude-toolkit")],
        *_build_deny_rules(lane),
    ]
    assert set(perms) == {"defaultMode", "blockReadsOutsideWorkingDirectories", "additionalDirectories", "allow", "deny"}
    written = {line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("CLAUDE_LANE_WRITABLE_ROOT=")}
    assert written == roots


def test_a_build_lane_cannot_write_the_dispatch_records(tmp_path: Path) -> None:
    # <lane-scratch>/dispatch holds each row's gate base, and the other folders
    # hold every lane's results, settings and locks; the per-user temp dir Claude
    # Code always allows can contain the scratch, so all four are write-denied.
    lane = Lane(tmp_path)
    result = lane.run(["--dry-run", *lane.args()])
    assert result.returncode == 0, result.stderr
    settings = _settings_block(result.stdout)
    denied = [str(lane.scratch / name) for name in BUILD_DENIED]
    assert settings["sandbox"]["filesystem"]["denyWrite"] == denied
    written = {line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("CLAUDE_LANE_WRITABLE_ROOT=")}
    for folder in denied:
        assert "Edit(/%s/**)" % folder in settings["permissions"]["deny"]
        assert not any(folder == root or folder.startswith(root + "/") for root in written)


def test_a_build_lane_cannot_start_agents_and_a_review_lane_is_unchanged(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    build = lane.run(["--dry-run", *lane.args()])
    review = lane.run(["--dry-run", *_review_args(lane)])
    assert (build.returncode, review.returncode) == (0, 0), build.stderr + review.stderr
    assert "Agent" in _settings_block(build.stdout)["permissions"]["deny"]
    assert _settings_block(review.stdout)["permissions"]["deny"] == [
        "Edit(~" + "/.claude/**)", "Edit(~" + "/.omp/**)",
        *["Edit(/%s/**)" % (lane.config / name) for name in ("harness-core", "claude-toolkit")],
        "Edit(/%s/**)" % (lane.scratch / "dispatch"), "Bash(git push:*)", "Bash(gh:*)", "Edit", "Write", "NotebookEdit",
    ]


def test_reads_outside_the_roots_are_denied(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    result = lane.run(["--dry-run", *lane.args()])
    assert result.returncode == 0, result.stderr
    settings = _settings_block(result.stdout)
    filesystem = settings["sandbox"]["filesystem"]
    assert filesystem["denyRead"] == ["~/"], "the home directory must be read-denied"
    assert filesystem["allowRead"] == [str(lane.wt), str(lane.git_common), str(lane.handback), *GIT_CONFIG_READS]
    assert settings["permissions"]["blockReadsOutsideWorkingDirectories"] is True


def test_network_is_closed_to_every_host(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    result = lane.run(["--dry-run", *lane.args()])
    assert result.returncode == 0, result.stderr
    network = _settings_block(result.stdout)["sandbox"]["network"]
    assert network["allowedDomains"] == [], "no host may be pre-allowed"
    assert network["strictAllowlist"] is True, "hosts outside the allowlist must be refused, not prompted"
    assert network["deniedDomains"] == ["github.com", "*.github.com"]


def test_sandbox_never_falls_back_to_unsandboxed(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    result = lane.run(["--dry-run", *lane.args()])
    assert result.returncode == 0, result.stderr
    sandbox = _settings_block(result.stdout)["sandbox"]
    assert sandbox["enabled"] is True
    assert sandbox["failIfUnavailable"] is True, "a sandbox that cannot start must stop the lane"
    assert sandbox["allowUnsandboxedCommands"] is False


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    before = sorted(str(p) for p in lane.scratch.rglob("*"))
    result = lane.run(["--dry-run", *lane.args()])
    assert result.returncode == 0, result.stderr
    assert sorted(str(p) for p in lane.scratch.rglob("*")) == before
    assert not lane.record.exists()


# --- live launch with only argv ---------------------------------------------


def test_launch_needs_only_argv(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    dry = lane.run(["--dry-run", *lane.args()])
    result = lane.run(lane.args())
    assert result.returncode == 0, result.stderr
    assert lane.settings.read_text(encoding="utf-8") == json.dumps(_settings_block(dry.stdout), indent=2) + "\n"
    record = lane.record.read_text(encoding="utf-8").splitlines()
    assert record[0] == "cwd=%s" % lane.wt
    args = [line[len("arg=") :] for line in record if line.startswith("arg=")]
    assert args[:12] == [
        "-p", "--model", MODEL, "--settings", str(lane.settings),
        "--setting-sources", "user", "--permission-prompts", "none",
        "--output-format", "json", args[11],
    ]
    assert str(lane.brief) in args[11]
    assert json.loads(lane.result.read_text(encoding="utf-8")) == {"result": "ok"}
    done = lane.result.parent / "R7-build-r2.done"
    assert done.read_text(encoding="utf-8") == "0\n"
    rows = (lane.scratch / "lane-roots.tsv").read_text(encoding="utf-8").splitlines()
    assert rows[1].split("\t")[:3] == [str(lane.wt), str(lane.repo), "lane"]
    assert "LANE_WAIT_COMMAND=" in result.stdout


def test_relaunch_with_identical_settings_is_accepted(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    assert lane.run(lane.args()).returncode == 0
    lane.record.unlink()
    again = lane.run(lane.args(result=str(lane.scratch / "results" / "R7-build-r2-again.json")))
    assert again.returncode == 0, again.stderr
    assert lane.record.exists()


def test_done_file_carries_the_lane_exit_status(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.set_stub_exit(7)
    result = lane.run(lane.args())
    assert result.returncode == 7
    assert (lane.result.parent / "R7-build-r2.done").read_text(encoding="utf-8") == "7\n"


def test_launch_environment_carries_the_worktree_git_identity(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    name = _git("config", "--get", "user.name", cwd=lane.wt).rstrip("\n")
    email = _git("config", "--get", "user.email", cwd=lane.wt).rstrip("\n")
    assert (name, email) == (IDENTITY["user.name"], IDENTITY["user.email"])
    expected = {
        "GIT_AUTHOR_NAME": name,
        "GIT_COMMITTER_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_EMAIL": email,
    }
    dry = lane.run(["--dry-run", *lane.args()])
    assert dry.returncode == 0, dry.stderr
    shown = [line for line in dry.stdout.splitlines() if line.startswith("DRY-RUN env ")]
    assert shown == ["DRY-RUN env %s" % shlex.quote("%s=%s" % (var, expected[var])) for var in sorted(expected)]
    assert set(SEAT_IDENTITY_ENV) == set(expected)
    assert set(SEAT_IDENTITY_ENV.values()).isdisjoint(expected.values())
    result = lane.run(lane.args(), env=SEAT_IDENTITY_ENV)
    assert result.returncode == 0, result.stderr
    record = lane.record.read_text(encoding="utf-8").splitlines()
    carried = dict(line[len("env=") :].split("=", 1) for line in record if line.startswith("env="))
    assert carried == expected, record


def test_lane_commit_carries_the_configured_identity_without_a_readable_gitconfig(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    # A scratch repo that names no identity of its own: the commit's author can
    # come only from the environment the launcher hands the lane.
    scratch_repo = tmp_path / "scratch-repo"
    scratch_repo.mkdir()
    _git("init", "-q", cwd=scratch_repo)
    unset = subprocess.run(
        [GIT, "-C", str(scratch_repo), "config", "--get", "user.email"],
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
    )
    assert unset.returncode == 1 and unset.stdout == "", "the scratch repo must name no identity"
    lane.set_stub_commit(scratch_repo)
    result = lane.run(lane.args(), env={**_no_gitconfig_env(tmp_path / "empty-home"),
                                      **SEAT_IDENTITY_ENV, "XDG_CONFIG_HOME": str(lane.config)})
    assert result.returncode == 0, result.stderr
    record = lane.record.read_text(encoding="utf-8").splitlines()
    identity = "%s <%s>" % (IDENTITY["user.name"], IDENTITY["user.email"])
    assert "author=%s" % identity in record, record
    assert "committer=%s" % identity in record, record


def test_claude_missing_exits_69(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    only = tmp_path / "only"
    only.mkdir()
    (only / "python3").symlink_to(os.path.realpath(sys.executable))
    (only / "git").symlink_to(os.path.realpath(GIT))
    result = lane.run(lane.args(), path=str(only))
    assert result.returncode == 69, result.stderr
    assert result.stderr.strip() == "claude_lane_claude_missing"
    assert not lane.settings.exists()


# --- fail-closed refusals, one per case -------------------------------------


def test_refuses_relative_worktree(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(worktree="wt")), "claude_lane_worktree_relative")


def test_refuses_missing_worktree(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(worktree=str(tmp_path / "nope"))), "claude_lane_worktree_missing")


def test_refuses_primary_checkout(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(worktree=str(lane.repo))), "claude_lane_worktree_not_linked")


def test_refuses_worktree_subdirectory(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    sub = lane.wt / "sub"
    sub.mkdir()
    _assert_refused(lane, lane.run(lane.args(worktree=str(sub))), "claude_lane_worktree_not_linked")


def test_refuses_relative_handback(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(handback="scratch/handback/R7-r2")), "claude_lane_handback_relative")


def test_refuses_missing_handback(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    missing = lane.scratch / "handback" / "R8-r1"
    _assert_refused(lane, lane.run(lane.args(handback=str(missing))), "claude_lane_handback_missing")


def test_refuses_handback_outside_scratch_shape(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    loose = tmp_path / "loose" / "R7-r2"
    loose.mkdir(parents=True)
    _assert_refused(lane, lane.run(lane.args(handback=str(loose))), "claude_lane_handback_shape")


def test_refuses_handback_without_round(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    bare = lane.scratch / "handback" / "R7"
    bare.mkdir()
    _assert_refused(lane, lane.run(lane.args(handback=str(bare))), "claude_lane_handback_shape")


def test_refuses_relative_brief(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(brief="brief.md")), "claude_lane_brief_relative")


def test_refuses_missing_brief(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(brief=str(tmp_path / "none.md"))), "claude_lane_brief_missing")


def test_refuses_empty_brief(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.brief.write_text("", encoding="utf-8")
    _assert_refused(lane, lane.run(lane.args()), "claude_lane_brief_missing")


def test_refuses_brief_outside_handback(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text("write ok\n", encoding="utf-8")
    result = lane.run(lane.args(brief=str(elsewhere)))
    _assert_refused(lane, result, "claude_lane_brief_outside_handback")


def test_refuses_symlinked_brief_whose_target_is_outside_handback(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    target = tmp_path / "target.md"
    target.write_text("write ok\n", encoding="utf-8")
    link = lane.handback / "link.md"
    link.symlink_to(target)
    result = lane.run(lane.args(brief=str(link)))
    _assert_refused(lane, result, "claude_lane_brief_outside_handback")


def test_refuses_empty_model(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(model="")), "claude_lane_model_unpinned")


def test_refuses_model_alias(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(model="sonnet")), "claude_lane_model_unpinned")


def test_refuses_model_with_context_suffix(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(model="claude-opus-5-5[1m]")), "claude_lane_model_unpinned")


def test_refuses_relative_result(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(result="out.json")), "claude_lane_result_relative")


def test_refuses_result_outside_results_dir(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    elsewhere = tmp_path / "elsewhere" / "out.json"
    _assert_refused(lane, lane.run(lane.args(result=str(elsewhere))), "claude_lane_result_outside_results")
    assert not elsewhere.parent.exists()


def test_refuses_result_through_a_symlinked_results_dir(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.result.parent.symlink_to(lane.handback)
    result = lane.run(lane.args())
    _assert_refused(lane, result, "claude_lane_result_outside_results")
    assert not (lane.handback / lane.result.name).exists()


def test_refuses_result_that_is_the_brief(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(result=str(lane.brief))), "claude_lane_result_collision")
    assert lane.brief.read_text(encoding="utf-8") == "write ok\n"


def test_refuses_result_that_is_the_settings_file(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(lane.args(result=str(lane.settings))), "claude_lane_result_collision")
    assert not lane.settings.exists()


def test_refuses_result_that_aliases_the_done_file_by_letter_case(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    alias = lane.result.parent / "r7-build-r2.done"
    _assert_refused(lane, lane.run(lane.args(result=str(alias))), "claude_lane_result_collision")
    assert not alias.exists()


def test_refuses_result_that_is_not_json(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    other = lane.result.parent / "R7-build-r2.txt"
    _assert_refused(lane, lane.run(lane.args(result=str(other))), "claude_lane_result_not_json")
    assert not other.exists()


def test_refuses_result_that_aliases_the_brief_by_letter_case(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    alias = lane.brief.parent / "BRIEF.md"
    _assert_refused(lane, lane.run(lane.args(result=str(alias))), "claude_lane_result_collision")
    assert lane.brief.read_text(encoding="utf-8") == "write ok\n"


def test_refuses_existing_result_on_dry_run(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.result.parent.mkdir(parents=True)
    lane.result.write_text("earlier attempt\n", encoding="utf-8")
    _assert_refused(lane, lane.run(["--dry-run", *lane.args()]), "claude_lane_result_exists")


def test_refuses_existing_result_without_truncating_it(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.result.parent.mkdir(parents=True)
    lane.result.write_text("earlier attempt\n", encoding="utf-8")
    _assert_refused(lane, lane.run(lane.args()), "claude_lane_result_exists")
    assert lane.result.read_text(encoding="utf-8") == "earlier attempt\n"


def test_refuses_existing_stderr_file(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.result.parent.mkdir(parents=True)
    stderr = lane.result.parent / "R7-build-r2.stderr.txt"
    stderr.write_text("earlier attempt\n", encoding="utf-8")
    _assert_refused(lane, lane.run(lane.args()), "claude_lane_result_exists")
    assert stderr.read_text(encoding="utf-8") == "earlier attempt\n"


def test_refuses_unsafe_root_path(tmp_path: Path) -> None:
    lane = Lane(tmp_path, wt_name="wt one")
    _assert_refused(lane, lane.run(lane.args()), "claude_lane_path_unsafe")


def test_refuses_scratch_inside_worktree(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    inner = lane.wt / "scratch" / "handback" / "R7-r2"
    inner.mkdir(parents=True)
    (inner / "brief.md").write_text("write ok\n", encoding="utf-8")
    args = lane.args(handback=str(inner), brief=str(inner / "brief.md"))
    _assert_refused(lane, lane.run(args), "claude_lane_scratch_in_writable_root")


def test_refuses_differing_settings_file(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.settings.parent.mkdir(parents=True)
    lane.settings.write_text('{"sandbox": {"enabled": false}}\n', encoding="utf-8")
    _assert_refused(lane, lane.run(lane.args()), "claude_lane_settings_differs")
    assert lane.settings.read_text(encoding="utf-8") == '{"sandbox": {"enabled": false}}\n'


def test_refuses_differing_settings_file_on_dry_run(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.settings.parent.mkdir(parents=True)
    lane.settings.write_text("{}\n", encoding="utf-8")
    _assert_refused(lane, lane.run(["--dry-run", *lane.args()]), "claude_lane_settings_differs")


def test_refuses_worktree_with_empty_user_email(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _git("config", "user.email", "", cwd=lane.repo)
    result = lane.run(lane.args(), env=_no_gitconfig_env(tmp_path / "empty-home"))
    _assert_refused(lane, result, "claude_lane_git_identity_missing")
    assert "user.email" in result.stderr, result.stderr
    assert not lane.settings.exists()


def test_refuses_worktree_without_user_name(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _git("config", "--unset", "user.name", cwd=lane.repo)
    result = lane.run(lane.args(), env=_no_gitconfig_env(tmp_path / "empty-home"))
    _assert_refused(lane, result, "claude_lane_git_identity_missing")
    assert "user.name" in result.stderr, result.stderr
    assert not lane.settings.exists()


@pytest.mark.parametrize("key", ["user.email", "user.name"])
def test_refuses_worktree_with_whitespace_only_identity(tmp_path: Path, key: str) -> None:
    lane = Lane(tmp_path)
    _git("config", key, "   ", cwd=lane.repo)
    result = lane.run(lane.args(), env=_no_gitconfig_env(tmp_path / "empty-home"))
    _assert_refused(lane, result, "claude_lane_git_identity_missing")
    assert key in result.stderr, result.stderr
    assert not lane.settings.exists()


def test_refuses_unknown_flag(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run(["--allow-write", "/", *lane.args()]), "claude_lane_usage")


# --- the model check and the caller's lock descriptor ------------------------


def test_check_model_judges_the_id_and_writes_nothing(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    before = sorted(str(path) for path in tmp_path.rglob("*"))
    good = lane.run(["--check-model", MODEL])
    assert (good.returncode, good.stdout, good.stderr) == (0, "", "")
    for bad in ("sonnet", "", MODEL + "[1m]", MODEL + "\n"):
        _assert_refused(lane, lane.run(["--check-model", bad]), "claude_lane_model_unpinned")
    for args in (["--check-model"], ["--check-model", MODEL, "x"]):
        _assert_refused(lane, lane.run(args), "claude_lane_usage")
    assert sorted(str(path) for path in tmp_path.rglob("*")) == before


def _run_with_fd(lane: Lane, args: list[str], fd: int) -> subprocess.CompletedProcess:
    env = {**os.environ, "XDG_CONFIG_HOME": str(lane.config),
           "PATH": "%s%s%s" % (lane.bin, os.pathsep, os.environ["PATH"])}
    return subprocess.run([BASH, str(LAUNCHER), *args], cwd=lane.tmp, env=env, text=True, capture_output=True,
                          timeout=60, pass_fds=(fd,))


def _lock_path(lane: Lane) -> Path:
    """The worktree's lock file, where the dispatcher and the queue keep it."""
    path = lane.scratch / "locks" / (
        "worktree-%s.lock" % hashlib.sha256(os.fsencode(lane.wt)).hexdigest()[:24])
    path.parent.mkdir(exist_ok=True)
    return path


@pytest.mark.parametrize("given", [True, False])
def test_lock_fd_never_reaches_claude(tmp_path: Path, given: bool) -> None:
    lane = Lane(tmp_path)
    lane._write_stub(["#!%s" % sys.executable, "import os, sys", "try:",
                      "    state = '%d:%d' % (os.fstat(int(os.environ['LANE_TEST_FD'])).st_dev,"
                      " os.fstat(int(os.environ['LANE_TEST_FD'])).st_ino)", "except OSError:",
                      "    state = 'closed'", "open(%r, 'w').write(state)" % str(lane.record)])
    with open(_lock_path(lane), "w") as lock:
        os.environ["LANE_TEST_FD"] = str(lock.fileno())
        try:
            result = _run_with_fd(lane, [*(["--lock-fd", str(lock.fileno())] if given else []), *lane.args()],
                                  lock.fileno())
        finally:
            del os.environ["LANE_TEST_FD"]
        assert result.returncode == 0, result.stderr
    assert lane.record.read_text() == "closed"
    assert os.listdir(lane.scratch / "locks") == [_lock_path(lane).name], "a holder record or a temporary file stayed"


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize("kind", ["other", "missing", "symlink", "directory"])
def test_refuses_a_lock_fd_that_is_not_the_worktrees_lock(tmp_path: Path, kind: str, dry: bool) -> None:
    lane = Lane(tmp_path)
    path, opened = _lock_path(lane), tmp_path / "opened"
    opened.touch()
    if kind == "other":
        path.touch()
    elif kind == "symlink":
        path.symlink_to(opened)
    elif kind == "directory":
        path.mkdir()
        opened = path
    before = os.listdir(path.parent)
    fd = os.open(opened, os.O_RDONLY)
    try:
        result = _run_with_fd(lane, [*(["--dry-run"] if dry else []), "--lock-fd", str(fd), *lane.args()], fd)
    finally:
        os.close(fd)
    _assert_refused(lane, result, "claude_lane_lock_fd_invalid")
    assert not lane.settings.exists() and os.listdir(path.parent) == before


@pytest.mark.parametrize("dry", [False, True])
def test_refuses_a_lock_fd_for_a_review_lane(tmp_path: Path, dry: bool) -> None:
    lane = Lane(tmp_path)
    with open(_lock_path(lane), "w") as lock:
        args = [*(["--dry-run"] if dry else []), "--lock-fd", str(lock.fileno()), *_review_args(lane)]
        _assert_refused(lane, _run_with_fd(lane, args, lock.fileno()), "claude_lane_usage")


def test_a_dry_run_with_the_lock_writes_no_record(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    with open(_lock_path(lane), "w") as lock:
        result = _run_with_fd(lane, ["--dry-run", "--lock-fd", str(lock.fileno()), *lane.args()], lock.fileno())
    assert result.returncode == 0, result.stderr
    assert os.listdir(lane.scratch / "locks") == [_lock_path(lane).name]


@pytest.mark.parametrize("kind", ["directory", "newline", "return", "not-utf-8"])
def test_a_holder_record_that_cannot_be_written_starts_nothing(tmp_path: Path, kind: str) -> None:
    lane = Lane(tmp_path)
    lock_path = _lock_path(lane)
    if kind == "directory":
        lock_path.with_suffix(".holder").mkdir()
    before = sorted(os.listdir(lock_path.parent))
    name = {"newline": "a\nb.json", "return": "a\rb.json", "not-utf-8": "a\udcffb.json"}.get(kind, lane.result.name)
    with open(lock_path, "w") as lock:
        args = ["--lock-fd", str(lock.fileno()), *lane.args(result=str(lane.result.with_name(name)))]
        result = _run_with_fd(lane, args, lock.fileno())
    _assert_refused(lane, result, "claude_lane_holder_unwritable")
    assert sorted(os.listdir(lock_path.parent)) == sorted({*before, lock_path.name})


def test_a_launch_that_stops_before_the_start_removes_its_record(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    # A folder where the done file goes: the old one cannot be cleared.
    (lane.result.parent / "R7-build-r2.done").mkdir(parents=True)
    with open(_lock_path(lane), "w") as lock:
        result = _run_with_fd(lane, ["--lock-fd", str(lock.fileno()), *lane.args()], lock.fileno())
    assert result.returncode == 1 and not lane.record.exists(), result.stderr
    assert os.listdir(lane.scratch / "locks") == [_lock_path(lane).name]


def test_a_holder_record_someone_else_put_there_stays(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    holder = _lock_path(lane).with_suffix(".holder")
    # Until the record is complete the launcher itself replaces it.
    lane._write_stub(["#!/bin/sh", "until grep -q -x \"gate=$$\" %s; do sleep 0.05; done" % holder,
                      "mv %s %s.first" % (holder, holder), "echo other > %s" % holder])
    with open(_lock_path(lane), "w") as lock:
        result = _run_with_fd(lane, ["--lock-fd", str(lock.fileno()), *lane.args()], lock.fileno())
    assert result.returncode == 0, result.stderr
    assert holder.read_text() == "other\n"


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize("kind", ["word", "closed", "standard", "huge", "pipe", "directory"])
def test_refuses_a_lock_fd_that_is_no_open_regular_file(tmp_path: Path, kind: str, dry: bool) -> None:
    lane = Lane(tmp_path)
    read, write = os.pipe()
    folder = os.open(tmp_path, os.O_RDONLY)
    try:
        fd = folder if kind == "directory" else read
        value = {"word": "eight", "closed": "199", "standard": "1", "huge": "9" * 30}.get(kind, str(fd))
        result = _run_with_fd(lane, [*(["--dry-run"] if dry else []), "--lock-fd", value, *lane.args()], fd)
    finally:
        for opened in (read, write, folder):
            os.close(opened)
    _assert_refused(lane, result, "claude_lane_lock_fd_invalid")
    assert not lane.settings.exists()


def test_refuses_a_lock_fd_with_no_value_or_given_twice(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _assert_refused(lane, lane.run([*lane.args(), "--lock-fd"]), "claude_lane_usage")
    with open(tmp_path / "lock", "w") as lock:
        twice = ["--lock-fd", str(lock.fileno())] * 2
        _assert_refused(lane, _run_with_fd(lane, [*twice, *lane.args()], lock.fileno()), "claude_lane_usage")


# --- the row's gate base record (build) and the read-only review lane --------


def _assert_record_refused(lane: Lane, result, token: str) -> None:
    _assert_refused(lane, result, token)
    assert not lane.settings.exists(), "a record refusal wrote the settings file"
    assert not lane.result.exists(), "a record refusal wrote the result"
    assert not (lane.result.parent / "R7-build-r2.stderr.txt").exists(), "a record refusal wrote the stderr file"
    assert not (lane.result.parent / "R7-build-r2.done").exists(), "a record refusal wrote the done file"


def _review_args(lane: Lane) -> list[str]:
    return ["--kind", "review", *lane.args(result=str(lane.scratch / "results" / "R7-review-r2.json"))]


def _foreign_commit(lane: Lane) -> str:
    """A commit on main after the lane branch was cut: not an ancestor of the lane's HEAD."""
    _git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "foreign",
         cwd=lane.repo)
    return subprocess.run([GIT, "rev-parse", "HEAD"], cwd=lane.repo, check=True, capture_output=True,
                          text=True).stdout.strip()


def test_a_build_lane_refuses_with_no_record(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.base_record.unlink()
    _assert_record_refused(lane, lane.run(lane.args()), "claude_lane_base_record_missing")


def test_a_build_lane_refuses_a_symlinked_record(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    target = tmp_path / "elsewhere.base"
    target.write_text(lane.head + "\n", encoding="ascii")
    lane.base_record.unlink()
    lane.base_record.symlink_to(target)
    _assert_record_refused(lane, lane.run(lane.args()), "claude_lane_base_record_malformed")


def test_a_build_lane_refuses_a_short_or_bare_record(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    for content in (lane.head[:7] + "\n", lane.head):
        lane.base_record.write_text(content, encoding="ascii")
        _assert_record_refused(lane, lane.run(lane.args()), "claude_lane_base_record_malformed")


def test_a_build_lane_refuses_a_fifo_record_without_hanging(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.base_record.unlink()
    os.mkfifo(lane.base_record)
    # The writer keeps the pipe open and has already written a valid line.
    writer = os.open(lane.base_record, os.O_RDWR | os.O_NONBLOCK)
    try:
        os.write(writer, (lane.head + "\n").encode("ascii"))
        started = time.monotonic()
        result = lane.run(lane.args())
        elapsed = time.monotonic() - started
    finally:
        os.close(writer)
    assert elapsed < 10, elapsed
    _assert_record_refused(lane, result, "claude_lane_base_record_malformed")


def test_a_build_lane_refuses_a_record_that_names_no_commit(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.base_record.write_text("f" * 40 + "\n", encoding="ascii")
    _assert_record_refused(lane, lane.run(lane.args()), "claude_lane_base_record_not_a_commit")


def test_a_build_lane_refuses_a_record_that_is_not_an_ancestor_of_head(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.base_record.write_text(_foreign_commit(lane) + "\n", encoding="ascii")
    _assert_record_refused(lane, lane.run(lane.args()), "claude_lane_base_record_not_ancestor")


def test_a_build_lane_refuses_a_record_that_resolves_inside_the_worktree(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    inside = lane.wt / "inside"
    inside.mkdir()
    (inside / "R7.base").write_text(lane.head + "\n", encoding="ascii")
    lane.base_record.unlink()
    lane.base_record.parent.rmdir()
    lane.base_record.parent.symlink_to(inside)
    _assert_record_refused(lane, lane.run(lane.args()), "claude_lane_base_record_unconfined")


def test_a_build_lane_launches_on_a_valid_record_and_never_rewrites_it(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    before = os.lstat(lane.base_record)
    result = lane.run(lane.args())
    assert result.returncode == 0, result.stderr
    assert lane.record.exists(), "claude did not run"
    assert (lane.result.parent / "R7-build-r2.done").read_text(encoding="utf-8") == "0\n"
    after = os.lstat(lane.base_record)
    assert lane.base_record.read_bytes() == (lane.head + "\n").encode("ascii")
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_a_build_dry_run_refuses_with_no_record(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.base_record.unlink()
    _assert_record_refused(lane, lane.run(["--dry-run", *lane.args()]), "claude_lane_base_record_missing")


def test_a_review_lanes_settings_deny_writes_to_the_worktree_and_the_git_common_dir(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    result = lane.run(["--dry-run", *_review_args(lane)])
    assert result.returncode == 0, result.stderr
    settings = _settings_block(result.stdout)
    dispatch = str(lane.handback.parent.parent / "dispatch")
    filesystem = settings["sandbox"]["filesystem"]
    assert filesystem["denyWrite"] == [dispatch, str(lane.wt), str(lane.git_common)]
    perms = settings["permissions"]
    for root in (lane.wt, lane.git_common):
        assert not any(rule.startswith("Edit(") and str(root) in rule for rule in perms["allow"]), perms["allow"]
    for tool in ("Edit", "Write", "NotebookEdit"):
        assert tool in perms["deny"], perms["deny"]
    assert perms["additionalDirectories"] == [str(lane.git_common), str(lane.handback)]
    assert filesystem["allowRead"] == [str(lane.wt), str(lane.git_common), str(lane.handback), *GIT_CONFIG_READS]


def test_a_build_lanes_settings_are_unchanged(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    result = lane.run(["--dry-run", "--kind", "build", *lane.args()])
    assert result.returncode == 0, result.stderr
    roots = [str(lane.wt), str(lane.git_common), str(lane.handback)]
    expected = {
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "filesystem": {
                "denyRead": ["~/"],
                "allowRead": [*roots, *GIT_CONFIG_READS],
                "denyWrite": [str(lane.scratch / name) for name in BUILD_DENIED],
            },
            "network": {
                "allowedDomains": [],
                "deniedDomains": ["github.com", "*.github.com"],
                "strictAllowlist": True,
            },
        },
        "permissions": {
            "defaultMode": "acceptEdits",
            "blockReadsOutsideWorkingDirectories": True,
            "additionalDirectories": [str(lane.git_common), str(lane.handback)],
            "allow": ["Edit(/%s/**)" % root for root in roots],
            "deny": ["Edit(~" + "/.claude/**)", "Edit(~" + "/.omp/**)",
                     *["Edit(/%s/**)" % (lane.config / name) for name in ("harness-core", "claude-toolkit")],
                     *_build_deny_rules(lane)],
        },
    }
    assert result.stdout.split("DRY-RUN settings\n", 1)[1] == json.dumps(expected, indent=2) + "\n"


def test_a_review_lane_needs_no_record(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.base_record.unlink()
    result = lane.run(_review_args(lane))
    assert result.returncode == 0, result.stderr
    assert lane.record.exists(), "claude did not run"
    assert not lane.base_record.exists()


def test_a_review_lane_cannot_write_the_dispatch_records_either(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    result = lane.run(["--dry-run", *_review_args(lane)])
    assert result.returncode == 0, result.stderr
    settings = _settings_block(result.stdout)
    dispatch = str(lane.handback.parent.parent / "dispatch")
    assert dispatch in settings["sandbox"]["filesystem"]["denyWrite"]
    assert "Edit(/%s/**)" % dispatch in settings["permissions"]["deny"]


def test_settings_rendered_before_this_change_for_a_review_round_are_refused(tmp_path: Path) -> None:
    # Before this change a review lane rendered the build shape; that file now
    # differs, and a new round renders new settings.
    lane = Lane(tmp_path)
    build = lane.run(["--dry-run", *lane.args()])
    assert build.returncode == 0, build.stderr
    lane.settings.parent.mkdir(parents=True)
    lane.settings.write_text(build.stdout.split("DRY-RUN settings\n", 1)[1], encoding="utf-8")
    _assert_refused(lane, lane.run(_review_args(lane)), "claude_lane_settings_differs")


def test_claude_lane_build_reads_the_record_before_the_settings_file_is_written(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.base_record.unlink()
    result = lane.run(lane.args())
    assert result.returncode == 2, result.stderr
    assert result.stderr.splitlines()[0] == "claude_lane_base_record_missing", result.stderr
    assert not lane.settings.exists(), "the settings file was written before the record was read"


def test_a_review_lanes_receipt_names_only_the_handback_dir_as_writable(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    result = lane.run(["--dry-run", *_review_args(lane)])
    assert result.returncode == 0, result.stderr
    written = [line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("CLAUDE_LANE_WRITABLE_ROOT=")]
    assert written == [str(lane.handback)]


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize("case", ["missing", "directory", "dangling", "fifo", "unreadable"])
def test_protected_file_required(tmp_path, monkeypatch, case, dry):
    lane = Lane(tmp_path)
    if case == "missing":
        lane.protected.rename(lane.protected.with_suffix(".saved"))
    elif case == "directory":
        lane.protected.rename(lane.protected.with_suffix(".saved"))
        lane.protected.mkdir()
    elif case == "dangling":
        lane.protected.rename(lane.protected.with_suffix(".saved"))
        lane.protected.symlink_to(lane.config / "absent")
    elif case == "fifo":
        lane.protected.rename(lane.protected.with_suffix(".saved"))
        os.mkfifo(lane.protected)
    else:
        lane.protected.chmod(0)
    result = lane.run([*(["--dry-run"] if dry else []), *lane.args()])
    _assert_refused(lane, result, "claude_lane_protected_paths_invalid")
    assert str(lane.protected) in result.stderr
    assert "DRY-RUN settings" not in result.stdout
    assert not lane.settings.exists()


@pytest.mark.parametrize("raw", [
    "{", "null", "[]", "{}", '{"schema":"wrong","deny_edit":[]}',
    '{"schema":"lane-protected-paths/v1","deny_edit":[],"extra":1}',
    '{"schema":"lane-protected-paths/v1","deny_edit":null}',
    '{"schema":"lane-protected-paths/v1","deny_edit":[],"deny_edit":[]}',
    '{"schema":"lane-protected-paths/v1","deny_edit":[NaN]}',
    '{"schema":"lane-protected-paths/v1","deny_edit":[Infinity]}',
    '{"schema":"lane-protected-paths/v1","deny_edit":[null]}',
    *[json.dumps({"schema": "lane-protected-paths/v1", "deny_edit": paths}) for paths in [
        ["relative"], ["/"], ["~/"], ["/a/"], ["/a//b"], ["/a/../b"], ["~/./a"],
        ["/a b"], ["/a/**"], ["/a(b)"], ["/é"], ["/a\n"], [3], ["/a", "/a"],
    ]],
])
def test_protected_document_invalid(tmp_path, raw):
    lane = Lane(tmp_path)
    lane.protected.write_text(raw)
    result = lane.run(["--dry-run", *lane.args()])
    _assert_refused(lane, result, "claude_lane_protected_paths_invalid")
    assert str(lane.protected) in result.stderr
    assert "DRY-RUN settings" not in result.stdout


@pytest.mark.parametrize("previous", [False, True])
def test_protected_order_and_explicit_empty(tmp_path, previous):
    lane = Lane(tmp_path)
    path = lane.protected
    if previous:
        folder = lane.config / "claude-toolkit"
        folder.mkdir()
        path = folder / path.name
        lane.protected.rename(path)
    for paths in (["~/state", "/srv/state-1", "~" + "/.dots_2"], []):
        path.write_text(json.dumps({"schema": "lane-protected-paths/v1", "deny_edit": paths}))
        result = lane.run(["--dry-run", *lane.args()])
        assert result.returncode == 0, result.stderr
        assert _settings_block(result.stdout)["permissions"]["deny"] == [
            "Edit(~" + "/.claude/**)",
            *["Edit(%s/**)" % (p if p.startswith("~/") else "/" + p) for p in paths],
            *["Edit(/%s/**)" % (lane.config / name) for name in ("harness-core", "claude-toolkit")],
            *_build_deny_rules(lane),
        ]


def test_protected_current_invalid_never_uses_previous(tmp_path):
    lane = Lane(tmp_path)
    previous = lane.config / "claude-toolkit"
    previous.mkdir()
    (previous / lane.protected.name).write_bytes(lane.protected.read_bytes())
    lane.protected.write_text("{}")
    _assert_refused(lane, lane.run(["--dry-run", *lane.args()]), "claude_lane_protected_paths_invalid")


@pytest.mark.parametrize("xdg", [None, "relative"])
def test_protected_home_config_fallback(tmp_path, xdg):
    lane = Lane(tmp_path)
    home = tmp_path / "isolated-home"
    home.mkdir()
    lane.config.rename(home / ".config")
    result = lane.run(["--dry-run", *lane.args()], env={"HOME": str(home), "XDG_CONFIG_HOME": xdg})
    assert result.returncode == 0, result.stderr
    denies = _settings_block(result.stdout)["permissions"]["deny"]
    for name in ("harness-core", "claude-toolkit"):
        assert "Edit(/%s/**)" % (home / ".config" / name) in denies


def _declared_engine(lane, monkeypatch, source=None):
    from test_lane_engine_identity import EngineRepo
    monkeypatch.setenv("XDG_CONFIG_HOME", str(lane.config))
    return EngineRepo(lane.tmp / "adapter", **({} if source is None else {"source": source}))


def test_protected_engine_union(tmp_path, monkeypatch):
    lane = Lane(tmp_path)
    _declared_engine(lane, monkeypatch)
    lane.protected.write_text(json.dumps({"schema": "lane-protected-paths/v1", "deny_edit": ["/machine", "/engine/state"]}))
    result = lane.run(["--dry-run", *lane.args()])
    assert result.returncode == 0, result.stderr
    assert _settings_block(result.stdout)["permissions"]["deny"] == [
        "Edit(~" + "/.claude/**)", "Edit(//machine/**)", "Edit(//engine/state/**)", "Edit(//engine/sessions/**)",
        *["Edit(/%s/**)" % (lane.config / name) for name in ("harness-core", "claude-toolkit")],
        *_build_deny_rules(lane),
    ]


@pytest.mark.parametrize("case,token", [
    ("declaration", "lane_engine_declaration_invalid"),
    ("unverified", "lane_engine_adapter_unverified"),
    ("contract", "lane_engine_contract_invalid"),
    ("call", "lane_engine_operation_failed"),
    ("response", "lane_engine_response_invalid"),
])
@pytest.mark.parametrize("dry", [False, True])
def test_protected_declared_engine_never_falls_back(tmp_path, monkeypatch, case, token, dry):
    lane = Lane(tmp_path)
    engine = _declared_engine(lane, monkeypatch)
    if case == "declaration":
        engine.declaration.write_text("{}")
    elif case == "unverified":
        (engine.path / "engine.py").write_text(engine.source + "\n# drift")
    elif case == "contract":
        engine.manifest["entries"]["X"] = {}
        engine.pin()
    elif case == "call":
        engine.source = 'def call(*args):\n    raise ValueError("roots unavailable")\n'
        engine.pin()
    else:
        engine.source = 'def call(*args):\n    return {"roots": []}\n'
        engine.pin()
    result = lane.run([*(["--dry-run"] if dry else []), *lane.args()])
    _assert_refused(lane, result, token)
    assert not lane.settings.exists()
    assert "DRY-RUN settings" not in result.stdout


def test_protected_unsafe_config_folder_refuses(tmp_path):
    lane = Lane(tmp_path)
    unsafe = tmp_path / "config(unsafe)"
    lane.config.rename(unsafe)
    result = lane.run(["--dry-run", *lane.args()], env={"XDG_CONFIG_HOME": str(unsafe)})
    _assert_refused(lane, result, "claude_lane_protected_paths_invalid")
    assert "lane-protected-paths.json" in result.stderr
    assert "DRY-RUN settings" not in result.stdout


# --- the files the global git config includes --------------------------------

INCLUDE_REFUSED = "claude_lane_git_include_unresolved"
NOT_A_PATH = "not written ~/ or absolute"
WRONG_PLACE = "neither ~" + "/.gitconfig* nor a file in ~" + "/.config/git"


def _home_file(lane: Lane, relative: str, text: str = "[core]\n\tautocrlf = false\n") -> Path:
    path = lane.user_home / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _include(lane: Lane, value: str) -> None:
    _home_file(lane, ".gitconfig", "[include]\n\tpath = %s\n" % value)


def _base_reads(lane: Lane) -> list[str]:
    return [str(lane.wt), str(lane.git_common), str(lane.handback), *GIT_CONFIG_READS]


def _allow_read(lane: Lane, **kwargs) -> list[str]:
    result = lane.run(["--dry-run", *lane.args()], **kwargs)
    assert result.returncode == 0, result.stderr
    return _settings_block(result.stdout)["sandbox"]["filesystem"]["allowRead"]


def _assert_include_refused(lane: Lane, why: str) -> None:
    result = lane.run(lane.args())
    _assert_refused(lane, result, INCLUDE_REFUSED)
    assert why in result.stderr, result.stderr
    assert not lane.settings.exists()


@pytest.mark.parametrize("kind", ["build", "review"])
def test_an_include_target_joins_the_read_list_once_and_nothing_else_changes(tmp_path: Path, kind: str) -> None:
    lane = Lane(tmp_path)
    args = lane.args() if kind == "build" else _review_args(lane)
    plain = lane.run(["--dry-run", *args])
    assert plain.returncode == 0, plain.stderr
    target = _home_file(lane, ".gitconfig-work")
    _home_file(lane, ".gitconfig",
               '[includeIf "gitdir:~/elsewhere/"]\n\tpath = ~' '/.gitconfig-work\n'
               "[include]\n\tpath = %s\n\tpath = ~//.gitconfig-work\n" % target)
    result = lane.run(["--dry-run", *args])
    assert result.returncode == 0, result.stderr
    settings = _settings_block(result.stdout)
    assert settings["sandbox"]["filesystem"]["allowRead"] == [*_base_reads(lane), str(target)]
    expected = _settings_block(plain.stdout)
    expected["sandbox"]["filesystem"]["allowRead"].append(str(target))
    assert settings == expected


def test_both_global_config_files_are_read_for_includes(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    first = _home_file(lane, ".config/git/identity")
    second = _home_file(lane, ".gitconfig-two")
    _include(lane, "~" + "/.config/git/identity")
    _home_file(lane, ".config/git/config", '[includeIf "onbranch:x"]\n\tpath = %s\n' % second)
    assert _allow_read(lane) == [*_base_reads(lane), str(first), str(second)]


# None of the last three keys is an include to git: no condition, another subsection, another section.
@pytest.mark.parametrize("config", [
    "",
    '[includeIf]\n\tpath = ~' '/.gitconfig-work\n[include "x"]\n\tpath = ~' '/.gitconfig-work\n'
    "[core]\n\tpath = relative\n",
])
def test_a_global_config_with_no_include_entries_changes_nothing(tmp_path: Path, config: str) -> None:
    lane = Lane(tmp_path)
    _home_file(lane, ".gitconfig-work")
    _home_file(lane, ".gitconfig", config)
    assert _allow_read(lane) == _base_reads(lane)


def test_a_home_reached_through_a_symlink_keeps_its_include(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    _home_file(lane, ".gitconfig-work")
    _include(lane, "~" + "/.gitconfig-work")
    link = tmp_path / "home-link"
    link.symlink_to(lane.user_home)
    assert _allow_read(lane, env={"HOME": str(link)}) == [*_base_reads(lane), str(link / ".gitconfig-work")]


@pytest.mark.parametrize("value", ["~" + "/.gitconfig-planted", "planted-relative"])
def test_an_include_planted_in_the_repository_config_adds_nothing(tmp_path: Path, value: str) -> None:
    lane = Lane(tmp_path)
    _home_file(lane, ".gitconfig-planted")
    _git("config", "include.path", value, cwd=lane.repo)
    _git("config", "extensions.worktreeConfig", "true", cwd=lane.repo)
    _git("config", "--worktree", "include.path", value, cwd=lane.wt)
    assert _allow_read(lane) == _base_reads(lane)


@pytest.mark.parametrize("config,why", [
    ("[include]\n\tpath = .gitconfig-work\n", NOT_A_PATH),
    ('[includeIf "gitdir:/never/"]\n\tpath = .gitconfig-work\n', NOT_A_PATH),
    ("[include]\n\tpath = ~someone/.gitconfig-work\n", NOT_A_PATH),
    ("[include]\n\tpath =\n", NOT_A_PATH),
    ("[include]\n\tpath\n", NOT_A_PATH),
    ("[include]\n\tpath = ~/./.gitconfig-work\n", "a . or .. segment"),
    ("[include]\n\tpath = ~" + "/.config/../.gitconfig-work\n", "a . or .. segment"),
    ('[include]\n\tpath = "~' + '/.gitconfig work"\n', "a character a rule cannot carry"),
    ("[include]\n\tpath = ~/identity\n", WRONG_PLACE),
    ("[include]\n\tpath = ~/sub/.gitconfig-work\n", WRONG_PLACE),
    ("[include]\n\tpath = ~" + "/.config/git/sub/identity\n", WRONG_PLACE),
    ("[include]\n\tpath = /etc/gitconfig-elsewhere\n", WRONG_PLACE),
    ("[include]\n\tpath = ~" + "/.gitconfig-absent\n", "not an existing regular file"),
])
def test_refuses_an_include_value_outside_the_accepted_forms(tmp_path: Path, config: str, why: str) -> None:
    lane = Lane(tmp_path)
    for name in (".gitconfig-work", ".gitconfig work", "identity", "sub/.gitconfig-work", ".config/git/sub/identity"):
        _home_file(lane, name)
    _home_file(lane, ".gitconfig", config)
    _assert_include_refused(lane, why)


@pytest.mark.parametrize("kind", ["directory", "fifo"])
def test_refuses_an_include_target_that_is_not_a_regular_file(tmp_path: Path, kind: str) -> None:
    lane = Lane(tmp_path)
    target = lane.user_home / ".gitconfig-odd"
    if kind == "directory":
        target.mkdir()
    else:
        os.mkfifo(target)
    _include(lane, "~" + "/.gitconfig-odd")
    _assert_include_refused(lane, "not an existing regular file")


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_refuses_an_include_target_a_symlink_moves(tmp_path: Path, kind: str) -> None:
    lane = Lane(tmp_path)
    if kind == "file":
        (lane.user_home / ".gitconfig-link").symlink_to(_home_file(lane, "identity"))
        _include(lane, "~" + "/.gitconfig-link")
    else:
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "identity").write_text("[core]\n", encoding="utf-8")
        (lane.user_home / ".config").mkdir()
        (lane.user_home / ".config" / "git").symlink_to(outside)
        _include(lane, "~" + "/.config/git/identity")
    _assert_include_refused(lane, "a symlink moves it")


@pytest.mark.parametrize("nested", [
    "[include]\n\tpath = ~" + "/.gitconfig-deeper\n",
    '[includeIf "gitdir:/never/"]\n\tpath = ~' + '/.gitconfig-deeper\n',
])
def test_refuses_an_include_target_with_includes_of_its_own(tmp_path: Path, nested: str) -> None:
    lane = Lane(tmp_path)
    _home_file(lane, ".gitconfig-deeper")
    _home_file(lane, ".gitconfig-work", nested)
    _include(lane, "~" + "/.gitconfig-work")
    _assert_include_refused(lane, "it has include entries of its own")


@pytest.mark.parametrize("broken", [".gitconfig", ".config/git/config", ".gitconfig-work"])
def test_refuses_a_config_file_git_cannot_parse(tmp_path: Path, broken: str) -> None:
    lane = Lane(tmp_path)
    _home_file(lane, ".gitconfig-work")
    _include(lane, "~" + "/.gitconfig-work")
    _home_file(lane, broken, "[include\n")
    _assert_include_refused(lane, "git cannot parse it")


@pytest.mark.parametrize("kind", ["directory", "dangling", "fifo"])
def test_refuses_a_global_config_that_is_not_a_regular_file(tmp_path: Path, kind: str) -> None:
    lane = Lane(tmp_path)
    config = lane.user_home / ".config" / "git" / "config"
    config.parent.mkdir(parents=True)
    if kind == "directory":
        config.mkdir()
    elif kind == "dangling":
        config.symlink_to(tmp_path / "absent")
    else:
        os.mkfifo(config)
    _assert_include_refused(lane, "not a regular file")
