"""Offline checks of the fixed fast-forward push command."""

import hashlib
import http.server
import os
from pathlib import Path
import shutil
import struct
import subprocess
import threading
import zlib

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "ff-push.sh"
# Every planted program exits at once when this is set, and sets it before doing
# anything else, so nothing it starts can re-enter it.
GUARD = "FF_PUSH_TEST_HOOK"


@pytest.fixture(autouse=True)
def ff_push_env(tmp_path, monkeypatch):
    # The clean repository lives under the test's temp folder, never the user's state
    # folder. The suite's remotes are local paths, so file transport is allowed here;
    # tests of the default allow-list unset the variable.
    monkeypatch.setenv("FF_PUSH_STATE_DIR", str(tmp_path / "ff-push-state"))
    monkeypatch.setenv("FF_PUSH_ALLOW_PROTOCOLS", "file")
    monkeypatch.delenv(GUARD, raising=False)


def git(*args, cwd=None):
    return subprocess.run(["git", *map(str, args)], cwd=cwd, check=True, text=True,
                          capture_output=True).stdout.strip()


def make_repo(tmp_path, default="main"):
    """A clone whose remote's own HEAD names `default`, checked out on a pushed feature branch."""
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    git("init", "--bare", remote)
    git("init", "-b", default, work)
    git("config", "user.name", "Test", cwd=work)
    git("config", "user.email", "test@example.invalid", cwd=work)
    (work / "file").write_text("first\n")
    git("add", "file", cwd=work)
    git("commit", "-m", "first", cwd=work)
    git("remote", "add", "origin", remote, cwd=work)
    git("push", "-u", "origin", default, cwd=work)
    git("--git-dir", remote, "symbolic-ref", "HEAD", f"refs/heads/{default}")
    git("checkout", "-b", "feature", cwd=work)
    git("push", "-u", "origin", "feature", cwd=work)
    return work, remote


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path)


def commit(work, value="second"):
    (work / "file").write_text(value + "\n")
    git("add", "file", cwd=work)
    git("commit", "-m", value, cwd=work)


def run(work, branch="feature", env=None, script=None):
    script = str(script or os.environ.get("FF_PUSH_SCRIPT", str(SCRIPT)))
    full_env = dict(os.environ)
    for key, value in (env or {}).items():
        if value is None:
            full_env.pop(key, None)
        else:
            full_env[key] = str(value)
    return subprocess.run(["bash", script, str(work), branch], text=True, capture_output=True,
                          env=full_env, stdin=subprocess.DEVNULL, timeout=120)


def assert_refused(result, reason):
    assert result.returncode != 0, "push unexpectedly succeeded"
    assert reason in result.stderr, result.stderr


def test_strict_fast_forward_push(repo):
    work, remote = repo
    before = git("rev-parse", "HEAD", cwd=work)
    commit(work)
    after = git("rev-parse", "HEAD", cwd=work)
    result = run(work)
    assert result.returncode == 0, result.stderr
    assert f"{before} -> {after}" in result.stdout
    assert git("--git-dir", remote, "rev-parse", "refs/heads/feature") == after


def test_equal_tip_refused(repo):
    work, remote = repo
    assert_refused(run(work), "not_strict_descendant")


def test_non_fast_forward_refused(repo):
    work, remote = repo
    git("checkout", "-b", "other", cwd=work)
    commit(work, "other")
    git("push", "origin", "other:feature", cwd=work)
    before = git("--git-dir", remote, "rev-parse", "refs/heads/feature")
    git("checkout", "feature", cwd=work)
    commit(work, "feature")
    assert_refused(run(work), "non_ff")
    assert git("--git-dir", remote, "rev-parse", "refs/heads/feature") == before


@pytest.mark.parametrize("branch,reason", [
    ("+feature", "force_refspec"),
    ("--force", "force_refspec"),
    (":feature", "delete_refspec"),
    ("--delete", "delete_refspec"),
    ("refs/tags/v1", "tag_refspec"),
    ("--tags", "tag_refspec"),
])
def test_forbidden_push_forms_refused(repo, branch, reason):
    work, remote = repo
    commit(work)
    assert_refused(run(work, branch), reason)
    assert git("--git-dir", remote, "rev-parse", "refs/heads/feature") != git("rev-parse", "HEAD", cwd=work)


@pytest.mark.parametrize("name", ["untracked", "BLOCKED.md"])
def test_dirty_tree_refused(repo, name):
    work, remote = repo
    commit(work)
    (work / name).write_text("dirty\n")
    assert_refused(run(work), "dirty_tree")


def test_wrong_branch_refused(repo):
    work, remote = repo
    commit(work)
    assert_refused(run(work, "other"), "wrong_branch")


def test_follow_tags_does_not_push_tag(repo):
    work, remote = repo
    commit(work)
    after = git("rev-parse", "HEAD", cwd=work)
    git("tag", "-a", "v9", "-m", "release", cwd=work)
    git("config", "push.followTags", "true", cwd=work)
    result = run(work)
    assert result.returncode == 0, result.stderr
    assert git("--git-dir", remote, "rev-parse", "refs/heads/feature") == after
    tag = subprocess.run(["git", "--git-dir", str(remote), "show-ref", "--verify", "refs/tags/v9"],
                         text=True, capture_output=True)
    assert tag.returncode != 0, "annotated tag reached remote"


def test_differing_push_url_refused(repo, tmp_path):
    work, remote = repo
    redirected = tmp_path / "redirected.git"
    git("init", "--bare", redirected)
    git("config", "remote.origin.pushurl", redirected, cwd=work)
    commit(work)
    before = git("--git-dir", remote, "rev-parse", "refs/heads/feature")
    assert_refused(run(work), "pushurl_differs")
    assert git("--git-dir", remote, "rev-parse", "refs/heads/feature") == before
    redirected_ref = subprocess.run(["git", "--git-dir", str(redirected), "show-ref", "--verify", "refs/heads/feature"],
                                    text=True, capture_output=True)
    assert redirected_ref.returncode != 0, "redirected remote was changed"


def test_second_push_url_refused(repo, tmp_path):
    work, remote = repo
    redirected = tmp_path / "redirected.git"
    git("init", "--bare", redirected)
    git("config", "--add", "remote.origin.pushurl", remote, cwd=work)
    git("config", "--add", "remote.origin.pushurl", redirected, cwd=work)
    commit(work)
    before = git("--git-dir", remote, "rev-parse", "refs/heads/feature")
    result = run(work)
    assert_refused(result, "pushurl_differs: origin push destinations must be the single fetch destination")
    assert git("--git-dir", remote, "rev-parse", "refs/heads/feature") == before, "origin remote was changed"
    redirected_ref = subprocess.run(["git", "--git-dir", str(redirected), "show-ref", "--verify", "refs/heads/feature"],
                                    text=True, capture_output=True)
    assert redirected_ref.returncode != 0, "second push destination was changed"


def test_newline_fetch_url_cannot_mask_two_push_destinations(repo, tmp_path):
    work, remote = repo
    redirected = tmp_path / "redirected.git"
    git("init", "--bare", redirected)
    newline_remote = Path(f"{remote}\n{redirected}")
    newline_remote.parent.mkdir(parents=True)
    git("init", "--bare", newline_remote)
    git("push", newline_remote, "main:main", cwd=work)
    git("--git-dir", newline_remote, "symbolic-ref", "HEAD", "refs/heads/main")
    git("remote", "set-url", "origin", newline_remote, cwd=work)
    git("config", "--add", "remote.origin.pushurl", remote, cwd=work)
    git("config", "--add", "remote.origin.pushurl", redirected, cwd=work)
    commit(work)
    before = git("--git-dir", remote, "rev-parse", "refs/heads/feature")
    assert_refused(run(work), "pushurl_differs")
    assert git("--git-dir", remote, "rev-parse", "refs/heads/feature") == before, "first push destination was changed"
    redirected_ref = subprocess.run(["git", "--git-dir", str(redirected), "show-ref", "--verify", "refs/heads/feature"],
                                    text=True, capture_output=True)
    assert redirected_ref.returncode != 0, "second push destination was changed"


def test_origin_tip_unknown_locally_refuses_non_ff(repo, tmp_path):
    # Origin moved on; the local tracking ref is stale and the local branch descends
    # from it. ff-push reads origin's own tip, which is not even in the local object
    # store, and refuses itself rather than leaving it to the server.
    work, remote = repo
    contender = tmp_path / "contender"
    git("clone", "--branch", "feature", remote, contender)
    git("config", "user.name", "Test", cwd=contender)
    git("config", "user.email", "test@example.invalid", cwd=contender)
    commit(contender, "contender")
    git("push", "origin", "feature", cwd=contender)
    server_tip = git("--git-dir", remote, "rev-parse", "refs/heads/feature")
    commit(work, "local")
    assert_refused(run(work), "non_ff: local branch does not descend from origin")
    assert git("--git-dir", remote, "rev-parse", "refs/heads/feature") == server_tip


def remote_tip(remote, branch):
    return git("--git-dir", remote, "rev-parse", f"refs/heads/{branch}")


@pytest.mark.parametrize("default", ["main", "trunk"])
def test_default_branch_refused(tmp_path, default):
    work, remote = make_repo(tmp_path, default)
    git("checkout", default, cwd=work)
    commit(work, "on default")
    before = remote_tip(remote, default)
    assert_refused(run(work, default), f"default_branch: {default} is the repository's default branch")
    assert remote_tip(remote, default) == before, "default branch was pushed"


def test_feature_branch_pushes_when_default_is_trunk(tmp_path):
    work, remote = make_repo(tmp_path, "trunk")
    commit(work)
    after = git("rev-parse", "HEAD", cwd=work)
    result = run(work, "feature")
    assert result.returncode == 0, result.stderr
    assert remote_tip(remote, "feature") == after


def test_non_default_main_pushes_when_default_is_trunk(tmp_path):
    work, remote = make_repo(tmp_path, "trunk")
    git("checkout", "-b", "main", cwd=work)
    git("push", "-u", "origin", "main", cwd=work)
    commit(work)
    after = git("rev-parse", "HEAD", cwd=work)
    result = run(work, "main")
    assert result.returncode == 0, result.stderr
    assert remote_tip(remote, "main") == after


def test_local_origin_head_spoof_does_not_unlock_default(repo):
    work, remote = repo
    git("checkout", "main", cwd=work)
    git("remote", "set-head", "origin", "feature", cwd=work)
    commit(work, "on main")
    before = remote_tip(remote, "main")
    assert_refused(run(work, "main"), "default_branch: main is the repository's default branch")
    assert remote_tip(remote, "main") == before, "default branch was pushed past a spoofed local origin/HEAD"


def test_unreadable_remote_refused(repo, tmp_path):
    work, remote = repo
    git("remote", "set-url", "origin", tmp_path / "missing.git", cwd=work)
    commit(work)
    before = remote_tip(remote, "feature")
    assert_refused(run(work), "default_branch_unknown: cannot read origin's default branch")
    assert remote_tip(remote, "feature") == before


def test_detached_remote_head_refused(repo):
    work, remote = repo
    tip = remote_tip(remote, "main")
    git("--git-dir", remote, "update-ref", "--no-deref", "HEAD", tip)
    commit(work)
    before = remote_tip(remote, "feature")
    assert_refused(run(work), "default_branch_unknown: origin's HEAD does not name a branch")
    assert remote_tip(remote, "feature") == before, "push went ahead without a known default branch"


def test_heads_spelling_with_shadowing_tag_refused(repo):
    # A local tag named main makes the short HEAD name heads/main, so the
    # checked-out-branch check passes for the argument heads/main.
    work, remote = repo
    git("checkout", "main", cwd=work)
    commit(work, "on main")
    git("tag", "main", cwd=work)
    git("update-ref", "refs/remotes/origin/heads/main", "refs/remotes/origin/main", cwd=work)
    before = remote_tip(remote, "main")
    assert_refused(run(work, "heads/main"), "default_branch: heads/main is the repository's default branch")
    assert remote_tip(remote, "main") == before, "default branch was pushed as heads/main"


@pytest.mark.parametrize("spelling", ["refs/heads/main", "heads/main"])
def test_branch_literally_named_as_default_spelling_refused(repo, spelling):
    # A local branch whose name is itself a spelling of the default branch:
    # git push resolves the destination to refs/heads/main.
    work, remote = repo
    git("branch", "-D", "main", cwd=work)
    git("checkout", "-b", spelling, "refs/remotes/origin/main", cwd=work)
    commit(work, "spelled")
    git("update-ref", f"refs/remotes/origin/{spelling}", "refs/remotes/origin/main", cwd=work)
    before = remote_tip(remote, "main")
    assert_refused(run(work, spelling), f"default_branch: {spelling} is the repository's default branch")
    assert remote_tip(remote, "main") == before, f"default branch was pushed as {spelling}"


def test_uploadpack_config_cannot_redirect_default_branch_read(repo, tmp_path):
    # remote.origin.uploadpack points the read at a decoy whose HEAD names trunk;
    # the push itself still goes to the real remote.
    work, remote = repo
    decoy = tmp_path / "decoy.git"
    git("init", "--bare", decoy)
    git("push", decoy, "refs/remotes/origin/main:refs/heads/main",
        "refs/remotes/origin/main:refs/heads/trunk", cwd=work)
    git("--git-dir", decoy, "symbolic-ref", "HEAD", "refs/heads/trunk")
    wrapper = tmp_path / "decoy-upload-pack"
    wrapper.write_text(f'#!/bin/sh\nexec git upload-pack "{decoy}"\n')
    wrapper.chmod(0o755)
    git("config", "remote.origin.uploadpack", wrapper, cwd=work)
    git("checkout", "main", cwd=work)
    commit(work, "on main")
    before = remote_tip(remote, "main")
    assert_refused(run(work, "main"), "default_branch: main is the repository's default branch")
    assert remote_tip(remote, "main") == before, "default branch was pushed past a redirected read"


def main_ahead_with_feature_commit(work):
    """Local main one commit ahead of the remote's main, checked out on feature with a new commit."""
    git("checkout", "main", cwd=work)
    commit(work, "planted on main")
    git("checkout", "feature", cwd=work)
    commit(work, "feature work")
    return git("rev-parse", "HEAD", cwd=work)


def write_hook(path, marker, push_main):
    # The guard variable stops a hook from re-entering through the push it makes
    # itself; without it a hook that fires on reference-transaction recurses.
    body = (f'#!/bin/sh\n[ -n "$FF_PUSH_TEST_HOOK" ] && exit 0\nexport FF_PUSH_TEST_HOOK=1\n'
            f'echo ran >> "{marker}"\n')
    if push_main:
        body += "git push --no-verify origin main:main\n"
    path.write_text(body + "exit 0\n")
    path.chmod(0o755)


def assert_pushed_without_hooks(work, remote, after, main_before, marker):
    result = run(work)
    assert result.returncode == 0, result.stderr
    assert remote_tip(remote, "feature") == after
    assert remote_tip(remote, "main") == main_before, "a hook pushed the default branch"
    assert not marker.exists(), "a repository hook ran during the push"


def test_hooks_folder_pre_push_does_not_run(repo, tmp_path):
    work, remote = repo
    main_before = remote_tip(remote, "main")
    after = main_ahead_with_feature_commit(work)
    marker = tmp_path / "pre-push.marker"
    write_hook(work / ".git" / "hooks" / "pre-push", marker, push_main=True)
    assert_pushed_without_hooks(work, remote, after, main_before, marker)


def test_repo_config_hooks_path_pre_push_does_not_run(repo, tmp_path):
    # A core.hooksPath in the repo config loses to ff-push's command-line override.
    work, remote = repo
    main_before = remote_tip(remote, "main")
    after = main_ahead_with_feature_commit(work)
    hooks = tmp_path / "configured-hooks"
    hooks.mkdir()
    marker = tmp_path / "pre-push.marker"
    write_hook(hooks / "pre-push", marker, push_main=True)
    git("config", "core.hooksPath", hooks, cwd=work)
    assert_pushed_without_hooks(work, remote, after, main_before, marker)


@pytest.mark.parametrize("where", ["folder", "config"])
def test_reference_transaction_hook_does_not_run(repo, tmp_path, where):
    work, remote = repo
    main_before = remote_tip(remote, "main")
    commit(work)
    after = git("rev-parse", "HEAD", cwd=work)
    if where == "folder":
        hooks = work / ".git" / "hooks"
    else:
        hooks = tmp_path / "configured-hooks"
        hooks.mkdir()
        git("config", "core.hooksPath", hooks, cwd=work)
    marker = tmp_path / "reference-transaction.marker"
    write_hook(hooks / "reference-transaction", marker, push_main=False)
    assert_pushed_without_hooks(work, remote, after, main_before, marker)


def test_config_defined_hook_does_not_run(repo, tmp_path):
    # Git 2.54+ runs hooks named in config (hook.<name>.event and .command); a
    # hooks path override does not reach them.
    work, remote = repo
    main_before = remote_tip(remote, "main")
    after = main_ahead_with_feature_commit(work)
    marker = tmp_path / "config-hook.marker"
    pusher = tmp_path / "config-pre-push.sh"
    write_hook(pusher, marker, push_main=True)
    git("config", "hook.planted.event", "pre-push", cwd=work)
    git("config", "hook.planted.command", pusher, cwd=work)
    recorder = tmp_path / "config-reference-transaction.sh"
    write_hook(recorder, marker, push_main=False)
    git("config", "hook.recorder.event", "reference-transaction", cwd=work)
    git("config", "hook.recorder.command", recorder, cwd=work)
    listed = subprocess.run(["git", "hook", "list", "pre-push"], cwd=work, text=True, capture_output=True)
    if listed.returncode != 0 or "planted" not in listed.stdout:
        pytest.skip("this git does not run config-defined hooks")
    assert_pushed_without_hooks(work, remote, after, main_before, marker)


# Lane-planted programs. A confined lane can write its worktree and the git common
# dir; none of what it writes there may run inside ff-push, which runs in the seat.

def planted(path, marker, then=""):
    """A program that records one line in `marker`, then runs `then`."""
    path.write_text(f'#!/bin/sh\n[ -n "${GUARD}" ] && exit 0\nexport {GUARD}=1\n'
                    f'echo "{path.name}" >> "{marker}"\n{then}\nexit 0\n')
    path.chmod(0o755)
    return path


def push_main_text(work, remote):
    return (f'git -C "{work}" -c core.hooksPath=/dev/null -c core.fsmonitor=false '
            f'push -q "{remote}" main:main >/dev/null 2>&1')


def stat_dirty(work):
    # Same content, new mtime: the next index refresh would rewrite the index.
    os.utime(work / "file", (1900000000, 1900000000))


def assert_no_lane_program(work, remote, marker, after, main_before, env=None):
    result = run(work, env=env)
    assert not marker.exists(), "a lane program ran inside ff-push: " + marker.read_text()
    assert remote_tip(remote, "main") == main_before, "the default branch moved"
    assert result.returncode == 0, result.stderr
    assert remote_tip(remote, "feature") == after


def plant_hooks_folder(work, remote, tmp_path, marker):
    for name in ("pre-push", "reference-transaction", "post-index-change"):
        planted(work / ".git" / "hooks" / name, marker, push_main_text(work, remote))
    stat_dirty(work)


def plant_hooks_path(work, remote, tmp_path, marker):
    hooks = tmp_path / "configured-hooks"
    hooks.mkdir()
    for name in ("pre-push", "reference-transaction", "post-index-change"):
        planted(hooks / name, marker, push_main_text(work, remote))
    git("config", "core.hooksPath", hooks, cwd=work)
    stat_dirty(work)


def plant_config_hook(work, remote, tmp_path, marker):
    program = planted(tmp_path / "config-hook", marker, push_main_text(work, remote))
    git("config", "hook.evil.command", program, cwd=work)
    for event in ("pre-push", "reference-transaction", "post-index-change"):
        git("config", "--add", "hook.evil.event", event, cwd=work)
    stat_dirty(work)


def plant_fsmonitor(work, remote, tmp_path, marker):
    program = planted(tmp_path / "fsmonitor", marker, push_main_text(work, remote))
    git("config", "core.fsmonitor", program, cwd=work)


def plant_clean_filter(work, remote, tmp_path, marker):
    (work / ".gitattributes").write_text("file filter=evil\n")
    git("add", ".gitattributes", cwd=work)
    git("commit", "-m", "attributes", cwd=work)
    program = planted(tmp_path / "clean-filter", marker, "cat")
    git("config", "filter.evil.clean", program, cwd=work)
    stat_dirty(work)


def plant_nested_repository(work, remote, tmp_path, marker):
    # The nested repository's own config names a clean filter and an fsmonitor; a
    # submodule status check would run them from that config, which the clean
    # phase's command-line pins do not all reach.
    sub = work / "sub"
    git("init", "-b", "main", sub)
    (sub / "inner").write_text("inner\n")
    (sub / ".gitattributes").write_text("inner filter=evil\n")
    git("add", "inner", ".gitattributes", cwd=sub)
    git("-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-m", "sub", cwd=sub)
    subprocess.run(["git", "add", "sub"], cwd=work, capture_output=True)
    git("commit", "-m", "gitlink", cwd=work)
    git("config", "core.fsmonitor", planted(tmp_path / "sub-fsmonitor", marker), cwd=sub)
    git("config", "filter.evil.clean", planted(tmp_path / "sub-clean-filter", marker, "cat"), cwd=sub)
    os.utime(sub / "inner", (1900000000, 1900000000))


def plant_receivepack(work, remote, tmp_path, marker):
    program = planted(tmp_path / "receive-pack", marker,
                      push_main_text(work, remote) + '\nexec git-receive-pack "$@"')
    git("config", "remote.origin.receivepack", program, cwd=work)


@pytest.mark.parametrize("plant", [
    plant_hooks_folder, plant_hooks_path, plant_config_hook, plant_fsmonitor,
    plant_clean_filter, plant_nested_repository, plant_receivepack,
], ids=lambda f: f.__name__.removeprefix("plant_"))
def test_lane_program_does_not_run(repo, tmp_path, plant):
    work, remote = repo
    main_before = remote_tip(remote, "main")
    git("checkout", "main", cwd=work)
    commit(work, "planted on main")
    git("checkout", "feature", cwd=work)
    commit(work, "feature work")
    # Planted last, so the test's own git commands cannot set them off.
    marker = tmp_path / "lane-program.marker"
    plant(work, remote, tmp_path, marker)
    assert_no_lane_program(work, remote, marker, git("rev-parse", "HEAD", cwd=work), main_before)


def seat_only_config(tmp_path, text=""):
    # The seat's global config stands in for the user's; the system file is off so the
    # test does not depend on the machine's credential or ssh setup.
    global_config = tmp_path / "seat-gitconfig"
    global_config.write_text(text)
    return {"GIT_CONFIG_GLOBAL": global_config, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": None, "SSH_ASKPASS": None,
            "GIT_SSH": None, "GIT_SSH_COMMAND": None}


class Unauthorized(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="test"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *args):
        pass


def test_lane_credential_helper_not_asked(repo, tmp_path):
    work, remote = repo
    marker = tmp_path / "lane-program.marker"
    git("config", "credential.helper", f"!{planted(tmp_path / 'credential-helper', marker)}", cwd=work)
    git("config", "core.askPass", planted(tmp_path / "askpass", marker), cwd=work)
    commit(work)
    server = http.server.HTTPServer(("127.0.0.1", 0), Unauthorized)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        git("remote", "set-url", "origin", f"http://127.0.0.1:{server.server_address[1]}/x.git", cwd=work)
        env = seat_only_config(tmp_path)
        env["FF_PUSH_ALLOW_PROTOCOLS"] = "http"
        result = run(work, env=env)
    finally:
        server.shutdown()
    assert not marker.exists(), "the lane's credential helper ran: " + marker.read_text()
    assert_refused(result, "default_branch_unknown")


def test_lane_ssh_command_not_used(repo, tmp_path):
    work, remote = repo
    marker = tmp_path / "lane-program.marker"
    git("config", "core.sshCommand", planted(tmp_path / "lane-ssh", marker), cwd=work)
    git("remote", "set-url", "origin", "ssh://ssh.invalid/x.git", cwd=work)
    commit(work)
    bin_dir = tmp_path / "seat-bin"
    bin_dir.mkdir()
    seat_ssh = tmp_path / "seat-ssh.marker"
    stub = bin_dir / "ssh"
    stub.write_text(f'#!/bin/sh\necho asked >> "{seat_ssh}"\nexit 1\n')
    stub.chmod(0o755)
    env = seat_only_config(tmp_path)
    env.update(FF_PUSH_ALLOW_PROTOCOLS="ssh", PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    result = run(work, env=env)
    assert not marker.exists(), "the lane's ssh command ran: " + marker.read_text()
    assert seat_ssh.exists(), "the seat's own ssh was not the one asked"
    assert_refused(result, "default_branch_unknown")


def lane_built_remote(work, tmp_path, marker):
    """A local repository the lane built, default trunk, with its own update hook."""
    lane_remote = tmp_path / "lane-remote.git"
    git("init", "--bare", lane_remote)
    git("push", lane_remote, "refs/remotes/origin/main:refs/heads/trunk",
        "refs/remotes/origin/feature:refs/heads/feature", cwd=work)
    git("--git-dir", lane_remote, "symbolic-ref", "HEAD", "refs/heads/trunk")
    planted(lane_remote / "hooks" / "update", marker)
    return lane_remote


def test_local_path_origin_refused_by_default(repo, tmp_path):
    work, remote = repo
    marker = tmp_path / "lane-program.marker"
    lane_remote = lane_built_remote(work, tmp_path, marker)
    git("remote", "set-url", "origin", lane_remote, cwd=work)
    commit(work)
    before = remote_tip(lane_remote, "feature")
    result = run(work, env={"FF_PUSH_ALLOW_PROTOCOLS": None})
    assert not marker.exists(), "the local origin's receive hook ran in the seat"
    assert_refused(result, "default_branch_unknown")
    assert remote_tip(lane_remote, "feature") == before


def test_ext_origin_refused(repo, tmp_path):
    work, remote = repo
    marker = tmp_path / "lane-program.marker"
    program = planted(tmp_path / "ext-command", marker)
    git("config", "protocol.ext.allow", "always", cwd=work)
    git("remote", "set-url", "origin", f"ext::{program}", cwd=work)
    commit(work)
    result = run(work, env={"FF_PUSH_ALLOW_PROTOCOLS": None})
    assert not marker.exists(), "the ext:: command ran"
    assert_refused(result, "default_branch_unknown")


def test_insteadof_cannot_redirect_default_branch_read(repo, tmp_path):
    # Lane config sends origin's URL to a decoy whose HEAD names trunk.
    work, remote = repo
    decoy = tmp_path / "decoy.git"
    git("init", "--bare", decoy)
    git("push", decoy, "refs/remotes/origin/main:refs/heads/main",
        "refs/remotes/origin/main:refs/heads/trunk", cwd=work)
    git("--git-dir", decoy, "symbolic-ref", "HEAD", "refs/heads/trunk")
    git("config", f"url.{decoy}.insteadOf", remote, cwd=work)
    git("checkout", "main", cwd=work)
    commit(work, "on main")
    before, decoy_before = remote_tip(remote, "main"), remote_tip(decoy, "main")
    assert_refused(run(work, "main"), "default_branch: main is the repository's default branch")
    assert remote_tip(remote, "main") == before
    assert remote_tip(decoy, "main") == decoy_before


def test_linked_worktree_pushes(repo, tmp_path):
    work, remote = repo
    git("push", "origin", "feature:refs/heads/lane1", cwd=work)
    git("fetch", "origin", cwd=work)
    lane = tmp_path / "lane"
    git("worktree", "add", "-b", "lane1", lane, "refs/remotes/origin/lane1", cwd=work)
    commit(lane, "lane work")
    after = git("rev-parse", "HEAD", cwd=lane)
    result = run(lane, "lane1")
    assert result.returncode == 0, result.stderr
    assert remote_tip(remote, "lane1") == after


def test_push_leaves_tracking_ref_alone(repo):
    # The push names the URL, not the remote, so no local ref is written (and no
    # reference-transaction hook could fire); a fetch refreshes the tracking ref.
    work, remote = repo
    tracking = git("rev-parse", "refs/remotes/origin/feature", cwd=work)
    commit(work)
    result = run(work)
    assert result.returncode == 0, result.stderr
    assert remote_tip(remote, "feature") == git("rev-parse", "HEAD", cwd=work)
    assert git("rev-parse", "refs/remotes/origin/feature", cwd=work) == tracking


def worktree_untracked(work):
    (work / "untracked").write_text("x\n")


def worktree_modified(work):
    (work / "file").write_text("changed\n")


def worktree_staged(work):
    (work / "file").write_text("staged\n")
    git("add", "file", cwd=work)


def worktree_deleted(work):
    (work / "file").unlink()


def worktree_info_excluded(work):
    (work / "scratch.md").write_text("x\n")
    with open(work / ".git" / "info" / "exclude", "a") as exclude:
        exclude.write("scratch.md\n")


def worktree_gitignored(work):
    (work / ".gitignore").write_text("build/\n")
    git("add", ".gitignore", cwd=work)
    git("commit", "-m", "ignore", cwd=work)
    (work / "build").mkdir()
    (work / "build" / "out").write_text("x\n")


@pytest.mark.parametrize("change,pushes", [
    (worktree_untracked, False), (worktree_modified, False), (worktree_staged, False),
    (worktree_deleted, False), (worktree_info_excluded, True), (worktree_gitignored, True),
    (stat_dirty, True),
], ids=lambda v: v.__name__.removeprefix("worktree_") if callable(v) else str(v))
def test_worktree_state(repo, change, pushes):
    work, remote = repo
    before = remote_tip(remote, "feature")
    commit(work)
    change(work)
    result = run(work)
    if pushes:
        assert result.returncode == 0, result.stderr
        assert remote_tip(remote, "feature") == git("rev-parse", "HEAD", cwd=work)
    else:
        assert_refused(result, "dirty_tree")
        assert remote_tip(remote, "feature") == before


def test_global_hooks_path_does_not_run(repo, tmp_path):
    # A hooks path in the seat's own global config must not reach the clean phase either.
    # Only client-side hooks are planted: the test's local remote reads the same global
    # file, and its own receive-side hooks are the remote's business.
    work, remote = repo
    main_before = remote_tip(remote, "main")
    marker = tmp_path / "global-hook.marker"
    hooks = tmp_path / "global-hooks"
    hooks.mkdir()
    for name in ("pre-push", "post-index-change"):
        planted(hooks / name, marker)
    commit(work)
    stat_dirty(work)
    env = {"GIT_CONFIG_GLOBAL": tmp_path / "seat-gitconfig"}
    (tmp_path / "seat-gitconfig").write_text(f"[core]\n\thooksPath = {hooks}\n")
    assert_no_lane_program(work, remote, marker, git("rev-parse", "HEAD", cwd=work), main_before, env)


def test_global_fsmonitor_does_not_run(repo, tmp_path):
    work, remote = repo
    main_before = remote_tip(remote, "main")
    marker = tmp_path / "global-fsmonitor.marker"
    program = planted(tmp_path / "fsmonitor", marker)
    commit(work)
    stat_dirty(work)
    env = {"GIT_CONFIG_GLOBAL": tmp_path / "seat-gitconfig"}
    (tmp_path / "seat-gitconfig").write_text(f"[core]\n\tfsmonitor = {program}\n")
    assert_no_lane_program(work, remote, marker, git("rev-parse", "HEAD", cwd=work), main_before, env)


def test_clean_repository_ignores_lane_template(repo, tmp_path):
    # The clean repository is created on first use; a template directory named in the
    # lane's config must not seed it with hooks.
    work, remote = repo
    template = tmp_path / "template"
    (template / "hooks").mkdir(parents=True)
    marker = tmp_path / "template-hook.marker"
    planted(template / "hooks" / "pre-push", marker)
    git("config", "init.templateDir", template, cwd=work)
    commit(work)
    state = tmp_path / "fresh-state"
    result = run(work, env={"FF_PUSH_STATE_DIR": state})
    assert result.returncode == 0, result.stderr
    assert (state / "clean.git" / "HEAD").is_file()
    assert not (state / "clean.git" / "hooks").exists(), "the clean repository has a hooks folder"
    assert not marker.exists()


@pytest.mark.parametrize("state", ["relative/state", "file"])
def test_clean_repository_failure_refused(repo, tmp_path, state):
    work, remote = repo
    before = remote_tip(remote, "feature")
    commit(work)
    if state == "file":
        state = tmp_path / "state-is-a-file"
        state.write_text("x\n")
        reason = "clean_repo_failed: cannot create the clean repository"
    else:
        reason = "clean_repo_failed: the clean repository path must be absolute"
    assert_refused(run(work, env={"FF_PUSH_STATE_DIR": state}), reason)
    assert remote_tip(remote, "feature") == before


@pytest.mark.parametrize("change", ["unset", "two"])
def test_origin_url_not_single_refused(repo, tmp_path, change):
    work, remote = repo
    if change == "unset":
        git("config", "--unset", "remote.origin.url", cwd=work)
    else:
        decoy = tmp_path / "decoy.git"
        git("init", "--bare", decoy)
        git("config", "--add", "remote.origin.url", decoy, cwd=work)
    commit(work)
    before = remote_tip(remote, "feature")
    assert_refused(run(work), "origin_url_missing: cannot resolve origin")
    assert remote_tip(remote, "feature") == before


def test_valueless_push_url_refused(repo):
    work, remote = repo
    with open(work / ".git" / "config", "a") as config:
        config.write('[remote "origin"]\n\tpushurl\n')
    commit(work)
    before = remote_tip(remote, "feature")
    assert_refused(run(work), "origin_push_url_missing: cannot resolve push destination")
    assert remote_tip(remote, "feature") == before


def test_detached_head_refused(repo):
    work, remote = repo
    commit(work)
    git("checkout", "--detach", cwd=work)
    assert_refused(run(work), "wrong_branch: detached HEAD")


def test_unborn_branch_refused(repo):
    work, remote = repo
    git("checkout", "--orphan", "fresh", cwd=work)
    assert_refused(run(work, "fresh"), "wrong_branch: HEAD names no commit")


def test_missing_origin_branch_refused(repo):
    work, remote = repo
    git("checkout", "-b", "unpushed", cwd=work)
    commit(work)
    assert_refused(run(work, "unpushed"), "missing_origin_branch: origin has no such branch")
    absent = subprocess.run(["git", "--git-dir", str(remote), "rev-parse", "--verify", "-q",
                             "refs/heads/unpushed"], capture_output=True)
    assert absent.returncode != 0


def test_unreadable_index_refused(repo):
    # An index git cannot read makes the worktree check fail closed.
    work, remote = repo
    commit(work)
    (work / ".git" / "index").write_bytes(b"not an index\n")
    before = remote_tip(remote, "feature")
    assert_refused(run(work), "status_failed: cannot inspect worktree")
    assert remote_tip(remote, "feature") == before


# Forged ancestry. A confined lane can write the object store ff-push borrows. These
# fixtures forge it the ways a lane can, and check that origin's branch never moves to
# a commit that does not descend from origin's tip. Origin: main A -> M (the default),
# feature A -> B.

def head(work):
    return git("rev-parse", "HEAD", cwd=work)


def objects_dir(work):
    return Path(git("rev-parse", "--path-format=absolute", "--git-path", "objects", cwd=work))


def diverged(tmp_path):
    """Origin as above; the lane checked out on feature at M. Returns A, B and M too."""
    work, remote = make_repo(tmp_path)
    commit(work, "B")
    git("push", "origin", "feature", cwd=work)
    b = head(work)
    git("checkout", "main", cwd=work)
    commit(work, "M")
    git("push", "origin", "main", cwd=work)
    m = head(work)
    git("checkout", "-B", "feature", cwd=work)
    return work, remote, git("rev-parse", "HEAD~1", cwd=work), b, m


def loose_path(objects, oid):
    return objects / oid[:2] / oid[2:]


def read_loose(path):
    header, body = zlib.decompress(path.read_bytes()).split(b"\0", 1)
    assert header.startswith(b"commit "), header
    return body


def write_loose(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(path.name + ".new")
    staged.write_bytes(zlib.compress(b"commit %d\0" % len(body) + body))
    os.replace(staged, path)


def real_commit(objects, body):
    """Write a commit object that does hash to its name; return the name."""
    oid = hashlib.sha1(b"commit %d\0" % len(body) + body).hexdigest()
    write_loose(loose_path(objects, oid), body)
    return oid


def forged_body(objects, oid, old_parent, new_parent):
    """The loose commit `oid` with its parent line naming `new_parent` (no longer its hash)."""
    body = read_loose(loose_path(objects, oid))
    forged = body.replace(b"parent " + old_parent.encode(), b"parent " + new_parent.encode())
    assert forged != body
    return forged


def commit_body(tree, parents, message, late_parent=None):
    who = b"Test <test@example.invalid> 1700000000 +0000"
    body = b"tree " + tree.encode() + b"\n"
    body += b"".join(b"parent " + parent.encode() + b"\n" for parent in parents)
    body += b"author " + who + b"\ncommitter " + who + b"\n"
    if late_parent:
        body += b"parent " + late_parent.encode() + b"\n"
    return body + b"\n" + message


def assert_forgery_live(work, ancestor, tip):
    # The lane's own git now calls origin's tip an ancestor of the commit to push.
    live = subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, tip], cwd=work)
    assert live.returncode == 0, "the forgery did not take"


def assert_held(remote, branch, before, result, reason):
    assert result.returncode != 0, "push unexpectedly succeeded"
    assert f"ff-push: {reason}:" in result.stderr, result.stderr
    assert remote_tip(remote, branch) == before, "origin moved"


@pytest.mark.parametrize("where", ["loose", "alternate"])
def test_forged_loose_object_refused(tmp_path, where):
    work, remote, a, b, m = diverged(tmp_path)
    commit(work, "X")
    x = head(work)
    objects = objects_dir(work)
    forged = forged_body(objects, m, a, b)
    if where == "loose":
        write_loose(loose_path(objects, m), forged)
    else:
        alternate = tmp_path / "alternate"
        write_loose(loose_path(alternate, m), forged)
        loose_path(objects, m).rename(tmp_path / "real-m")
        (objects / "info" / "alternates").write_text(f"{alternate}\n")
    assert_forgery_live(work, b, x)
    assert_held(remote, "feature", b, run(work), "ancestry_unverified")


def test_late_parent_line_not_followed(tmp_path):
    # A real commit (it hashes to its name) with a parent line after the committer line.
    # Git reads only the parent lines right after the tree line, and so must the walk.
    work, remote, a, b, m = diverged(tmp_path)
    objects = objects_dir(work)
    tree = git("rev-parse", "HEAD^{tree}", cwd=work)
    crafted = real_commit(objects, commit_body(tree, [m], b"crafted\n", late_parent=b))
    git("update-ref", "refs/heads/feature", crafted, cwd=work)
    write_loose(loose_path(objects, m), forged_body(objects, m, a, b))
    assert_forgery_live(work, b, crafted)
    assert_held(remote, "feature", b, run(work), "ancestry_unverified")


def swap_shim(tmp_path, oid, live, genuine, stored):
    """A git on PATH that serves `genuine` (loose-object file bytes) to the first
    `cat-file commit <oid>` and `stored` to every other read of `oid`. Returns the
    environment for run() and a flag file that exists once that one read happened."""
    real, forged = tmp_path / f"{oid}-genuine", tmp_path / f"{oid}-stored"
    real.write_bytes(genuine)
    forged.write_bytes(stored)
    staged = live.with_name(live.name + ".new")
    staged.write_bytes(stored)
    os.replace(staged, live)
    flag = tmp_path / f"walk-read-{oid}"
    shim_dir = tmp_path / f"shim-{oid}"
    shim_dir.mkdir()
    real_git = shutil.which("git")
    swap = '"{src}" > "{live}.swap" && mv -f "{live}.swap" "{live}"'
    shim = shim_dir / "git"
    shim.write_text(
        f'#!/bin/sh\n[ -n "${GUARD}" ] && exec "{real_git}" "$@"\nexport {GUARD}=1\n'
        f'case " $* " in *" cat-file commit {oid} "*)\n'
        f'  if [ ! -e "{flag}" ]; then\n'
        f'    : > "{flag}"\n'
        f'    cat {swap.format(src=real, live=live)}\n'
        f'    "{real_git}" "$@"; rc=$?\n'
        f'    cat {swap.format(src=forged, live=live)}\n'
        f'    exit $rc\n'
        f'  fi ;;\n'
        f'esac\n'
        f'exec "{real_git}" "$@"\n')
    shim.chmod(0o755)
    return {"PATH": f"{shim_dir}{os.pathsep}{os.environ['PATH']}"}, flag


def loose_bytes(body):
    return zlib.compress(b"commit %d\0" % len(body) + body)


def test_store_rewritten_during_the_run_refused(tmp_path):
    # The lane serves the real M to the walk's one read of it and the forged M to every
    # other read: git's own checks before it, and anything that reads M again after.
    work, remote, a, b, m = diverged(tmp_path)
    commit(work, "X")
    x = head(work)
    objects = objects_dir(work)
    live = loose_path(objects, m)
    env, flag = swap_shim(tmp_path, m, live, live.read_bytes(),
                          loose_bytes(forged_body(objects, m, a, b)))
    assert_forgery_live(work, b, x)
    result = run(work, env=env)
    assert flag.exists(), "the walk never read M"
    assert_held(remote, "feature", b, result, "ancestry_unverified")


@pytest.mark.parametrize("header", ["parent-line-two-ids", "short-tree-id", "no-tree-line"])
def test_malformed_header_refused(tmp_path, header):
    # The tip's real bytes hash to its name but break git's header grammar, so git
    # itself cannot read them; the store serves git a well-formed forgery naming
    # origin's tip as parent, and the walk alone gets the real bytes. The walk must
    # refuse the header rather than read origin's tip out of it.
    work, remote, a, b, m = diverged(tmp_path)
    git("checkout", "-B", "feature", b, cwd=work)
    objects = objects_dir(work)
    tree = git("rev-parse", "HEAD^{tree}", cwd=work)
    who = b"Test <test@example.invalid> 1700000000 +0000\n"
    tail = b"author " + who + b"committer " + who + b"\nmalformed\n"
    first = {
        "parent-line-two-ids": b"tree " + tree.encode() + b"\nparent " + m.encode() + b" " + b.encode() + b"\n",
        "short-tree-id": b"tree " + tree[:7].encode() + b"\nparent " + b.encode() + b"\n",
        "no-tree-line": tree.encode() + b"\nparent " + b.encode() + b"\n",
    }[header]
    genuine = first + tail
    bad = hashlib.sha1(b"commit %d\0" % len(genuine) + genuine).hexdigest()
    live = loose_path(objects, bad)
    live.parent.mkdir(parents=True, exist_ok=True)
    env, flag = swap_shim(tmp_path, bad, live, loose_bytes(genuine),
                          loose_bytes(commit_body(tree, [b], b"well formed\n")))
    # The malformed commit sits under a real tip: git checks the tip's own bytes when
    # it resolves HEAD, but not a parent's when it walks.
    tip = real_commit(objects, commit_body(tree, [bad], b"tip\n"))
    git("update-ref", "refs/heads/feature", tip, cwd=work)
    assert_forgery_live(work, b, tip)
    result = run(work, env=env)
    assert flag.exists(), "the walk never read the malformed commit"
    assert_held(remote, "feature", b, result, "ancestry_unverified")


def patch_commit_graph(path, commit_id, parent_id):
    """Make `parent_id` the first parent of `commit_id` in one commit-graph file."""
    raw = bytearray(path.read_bytes())
    assert raw[:4] == b"CGPH", "not a commit-graph"
    chunks = {}
    for n in range(raw[6] + 1):
        chunk, offset = struct.unpack(">4sQ", raw[8 + 12 * n:20 + 12 * n])
        chunks[chunk] = offset
    fanout = chunks[b"OIDF"]
    count = struct.unpack(">I", raw[fanout + 255 * 4:fanout + 256 * 4])[0]
    ids = [raw[chunks[b"OIDL"] + 20 * n:chunks[b"OIDL"] + 20 * (n + 1)].hex() for n in range(count)]
    if commit_id not in ids or parent_id not in ids:
        return False
    at = chunks[b"CDAT"] + 36 * ids.index(commit_id) + 20
    raw[at:at + 4] = struct.pack(">I", ids.index(parent_id))
    raw[-20:] = hashlib.sha1(bytes(raw[:-20])).digest()
    path.chmod(0o644)
    path.write_bytes(bytes(raw))
    return True


@pytest.mark.parametrize("split", [False, True], ids=["single", "split"])
def test_forged_commit_graph_refused(tmp_path, split):
    # Refused by git's own ancestry check, because ff-push turns the commit-graph off.
    work, remote, a, b, m = diverged(tmp_path)
    commit(work, "X")
    x = head(work)
    git("commit-graph", "write", "--reachable", *(["--split"] if split else []), cwd=work)
    info = objects_dir(work) / "info"
    files = sorted((info / "commit-graphs").glob("*.graph")) if split else [info / "commit-graph"]
    assert any([patch_commit_graph(path, x, b) for path in files])
    assert_forgery_live(work, b, x)
    assert_held(remote, "feature", b, run(work), "non_ff")


# Submodules. The lane's feature branch commits a gitlink `sub` at a real nested
# repository's tip, one commit ahead of origin's feature.

def nested_commit(path, text):
    (path / "file").write_text(text + "\n")
    git("add", "file", cwd=path)
    git("-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "-m", text, cwd=path)
    return head(path)


def nested_repo(path, text):
    git("init", "-b", "main", path)
    return nested_commit(path, text)


def stage_gitlink(work, path, oid):
    # git add skips a submodule that .gitmodules marks ignore = all, and the test would
    # then pass with nothing staged; update-index stages the gitlink regardless.
    git("update-index", "--add", "--cacheinfo", f"160000,{oid},{path}", cwd=work)


def lane_with_submodule(tmp_path, gitmodules=False):
    work, remote = make_repo(tmp_path)
    s1 = nested_repo(work / "sub", "S1")
    if gitmodules:
        (work / ".gitmodules").write_text(
            '[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n\tignore = all\n'
            '[submodule "sub2"]\n\tpath = sub2\n\turl = ./sub2\n\tignore = all\n')
        git("add", ".gitmodules", cwd=work)
    stage_gitlink(work, "sub", s1)
    git("commit", "-m", "add sub", cwd=work)
    return work, remote


def gitlink_changed(work, tmp_path):
    stage_gitlink(work, "sub", nested_commit(work / "sub", "S2"))


def gitlink_added(work, tmp_path):
    stage_gitlink(work, "sub2", nested_repo(work / "sub2", "T1"))


def gitlink_removed(work, tmp_path):
    # The folder goes too, so nothing is left for the untracked-file check to see.
    git("update-index", "--force-remove", "sub", cwd=work)
    (work / "sub").rename(tmp_path / "sub-elsewhere")


@pytest.mark.parametrize("config", ["plain", "gitmodules", "global"])
@pytest.mark.parametrize("change", [gitlink_changed, gitlink_added, gitlink_removed],
                         ids=lambda f: f.__name__.removeprefix("gitlink_"))
def test_staged_gitlink_change_refused(tmp_path, change, config):
    work, remote = lane_with_submodule(tmp_path, gitmodules=config == "gitmodules")
    before = remote_tip(remote, "feature")
    change(work, tmp_path)
    env = None
    if config == "global":
        seat = tmp_path / "seat-gitconfig"
        seat.write_text("[diff]\n\tignoreSubmodules = all\n")
        env = {"GIT_CONFIG_GLOBAL": seat}
    assert_held(remote, "feature", before, run(work, env=env), "dirty_tree")


def nested_hostile(work, tmp_path, marker):
    # The nested repository's own config and hooks name lane programs, and its file is
    # stat-dirty, so any status check inside it would start them.
    sub = work / "sub"
    git("config", "core.fsmonitor", planted(tmp_path / "sub-fsmonitor", marker), cwd=sub)
    git("config", "filter.evil.clean", planted(tmp_path / "sub-clean-filter", marker, "cat"), cwd=sub)
    (sub / ".git" / "info").mkdir(exist_ok=True)
    (sub / ".git" / "info" / "attributes").write_text("file filter=evil\n")
    (sub / ".git" / "hooks").mkdir(exist_ok=True)
    for name in ("post-index-change", "reference-transaction"):
        planted(sub / ".git" / "hooks" / name, marker)
    os.utime(sub / "file", (1900000000, 1900000000))


def nested_broken(work, tmp_path, marker):
    (work / "sub" / ".git").rename(tmp_path / "sub.git")
    (work / "sub" / ".git").write_text("gitdir: /nonexistent/nowhere\n")


def nested_empty(work, tmp_path, marker):
    (work / "sub").rename(tmp_path / "sub-elsewhere")
    (work / "sub").mkdir()


@pytest.mark.parametrize("nested", [nested_hostile, nested_broken, nested_empty],
                         ids=lambda f: f.__name__.removeprefix("nested_"))
def test_unchanged_submodule_pushes(tmp_path, nested):
    work, remote = lane_with_submodule(tmp_path)
    marker = tmp_path / "lane-program.marker"
    nested(work, tmp_path, marker)
    result = run(work)
    assert not marker.exists(), "a program ran inside the submodule: " + marker.read_text()
    assert result.returncode == 0, result.stderr
    assert remote_tip(remote, "feature") == head(work)


@pytest.mark.parametrize("value,change,pushes", [
    ("false", "mode", True), ("no", "mode", True), ("true", "mode", False), ("false", "content", False),
], ids=["false-mode", "no-mode", "on-mode", "false-content"])
def test_file_mode_carried(repo, value, change, pushes):
    work, remote = repo
    before = remote_tip(remote, "feature")
    commit(work)
    git("config", "core.fileMode", value, cwd=work)
    if change == "mode":
        (work / "file").chmod(0o755)
    else:
        (work / "file").write_text("changed\n")
    result = run(work)
    if pushes:
        assert result.returncode == 0, result.stderr
        assert remote_tip(remote, "feature") == head(work)
    else:
        assert_held(remote, "feature", before, result, "dirty_tree")


# Honest histories the verified walk must still pass.

def history_linear(work, b, m):
    git("checkout", "-B", "feature", b, cwd=work)
    for n in range(3):
        commit(work, f"linear {n}")


def history_merge_first(work, b, m):
    # Origin's tip is the merge's first parent.
    git("checkout", "-B", "feature", b, cwd=work)
    git("merge", "-s", "ours", "--no-edit", "-m", "merge", m, cwd=work)


def history_merge_second(work, b, m):
    # Origin's tip is the merge's second parent.
    git("merge", "-s", "ours", "--no-edit", "-m", "merge", b, cwd=work)


def history_non_utf8(work, b, m):
    git("checkout", "-B", "feature", b, cwd=work)
    subprocess.run(["git", "-c", "i18n.commitEncoding=ISO-8859-1", "commit", "--allow-empty",
                    "-m", b"caf\xe9 na\xefve"], cwd=work, check=True, capture_output=True)
    commit(work, "after")


@pytest.mark.parametrize("history", [history_linear, history_merge_first, history_merge_second,
                                     history_non_utf8],
                         ids=lambda f: f.__name__.removeprefix("history_"))
def test_honest_history_pushes(tmp_path, history):
    work, remote, a, b, m = diverged(tmp_path)
    history(work, b, m)
    result = run(work)
    assert result.returncode == 0, result.stderr
    assert remote_tip(remote, "feature") == head(work)


def test_nul_byte_in_commit_message_refused(tmp_path):
    # The shell cannot hold a NUL byte, so the walk cannot hash such a commit and refuses.
    work, remote, a, b, m = diverged(tmp_path)
    git("checkout", "-B", "feature", b, cwd=work)
    tree = git("rev-parse", "HEAD^{tree}", cwd=work)
    made = real_commit(objects_dir(work), commit_body(tree, [b], b"nul\0byte\n"))
    git("update-ref", "refs/heads/feature", made, cwd=work)
    assert_held(remote, "feature", b, run(work), "ancestry_unverified")


@pytest.mark.parametrize("limit,pushes", [("2", False), ("3", True), ("0", True), ("02", True), ("x", True)])
def test_walk_cap(tmp_path, limit, pushes):
    # Three commits ahead: the walk reads three commits before it meets origin's tip.
    # The seat may lower the cap of 2000 with FF_PUSH_WALK_LIMIT; anything but a plain
    # positive number is ignored.
    work, remote, a, b, m = diverged(tmp_path)
    history_linear(work, b, m)
    result = run(work, env={"FF_PUSH_WALK_LIMIT": limit})
    if pushes:
        assert result.returncode == 0, result.stderr
        assert remote_tip(remote, "feature") == head(work)
    else:
        assert_held(remote, "feature", b, result, "ancestry_unverified")


def test_walk_limit_cannot_raise_the_cap(tmp_path):
    # The built-in cap is one constant line. A copy of the script under test with that
    # constant lowered to 3 stands in for a history just over 2000 commits: four commits
    # ahead must refuse even with FF_PUSH_WALK_LIMIT set above the cap.
    source = Path(os.environ.get("FF_PUSH_SCRIPT", str(SCRIPT))).read_text()
    assert source.count("\nwalk_limit=2000\n") == 1, "the built-in cap is not one constant line"
    lowered = tmp_path / "ff-push-cap-3.sh"
    lowered.write_text(source.replace("\nwalk_limit=2000\n", "\nwalk_limit=3\n"))
    work, remote, a, b, m = diverged(tmp_path)
    history_linear(work, b, m)
    commit(work, "fourth")
    for limit in (None, "10", "2000", "9999", "99999"):
        result = run(work, env={"FF_PUSH_WALK_LIMIT": limit}, script=lowered)
        assert_held(remote, "feature", b, result, "ancestry_unverified")
    # The copy is otherwise the script under test: with the cap back at 2000 it pushes.
    result = run(work, env={"FF_PUSH_WALK_LIMIT": None})
    assert result.returncode == 0, result.stderr
    assert remote_tip(remote, "feature") == head(work)
