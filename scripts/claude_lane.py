#!/usr/bin/env python3
"""Launch one sandboxed Claude Code lane from its arguments alone.

usage: claude-lane.sh [--dry-run] [--kind build|review] [--lock-fd N] <worktree> <handback-dir> <brief> <model> <result>
       claude-lane.sh --check-model <model>
  The brief must live inside <handback-dir> and the result must be a new file in
  <lane-scratch>/results/. The lane cannot read outside its three roots, so copy any
  read-only material it needs into <handback-dir> or quote it in the brief.

The launcher renders the lane's sandbox settings itself, so a seat never
writes a launcher script or a settings file. Settings depend on the arguments,
required machine protected paths, the declared engine's roots, HOME,
XDG_CONFIG_HOME and the include entries of the global git config files; no
working directory or permission-widening flag is read.
A build lane's writable roots are the
worktree, its git common dir and the hand-back dir. A review lane's only
writable root is the hand-back dir: the worktree and the git common dir are
write-denied and the file-writing tools are denied, so a reviewer can never
move a ref or the HEAD a row's gate base is read from.

A build lane may not start sub-agents: its settings deny the Agent tool, as the
builder agent type does for a builder started with that tool. It is also
write-denied the lane scratch's dispatch, results, lane-settings and locks
folders, which hold other lanes' records and results.

A build lane needs its row's gate base, <lane-scratch>/dispatch/<ID>.base (one
line: a full 40-hex commit id, then a newline), which scripts/roll-dispatch.sh
writes before it renders the brief. The launcher reads it with
scripts/row_base.py, in --dry-run too, and never writes, replaces or removes
it; a missing or invalid record means the dispatcher was bypassed. A review
lane does not read it.

Every launch, including --dry-run, requires lane-protected-paths.json in the
overrides loader's current config folder (harness-core), falling back per file
to the previous folder (claude-toolkit). The base is absolute XDG_CONFIG_HOME,
otherwise HOME/.config. Install this file before running this launcher.
The document has exactly schema and deny_edit; schema is exactly
"lane-protected-paths/v1", and deny_edit is a list of unique strings. Each starts
with "~/" or "/", followed by one or more slash-separated [A-Za-z0-9._-]+
segments, none "." or "..", with no trailing slash. Duplicate JSON keys, nulls,
non-finite numbers and all other forms refuse claude_lane_protected_paths_invalid.
Only an explicitly written empty list means no machine additions.
The fixed Edit denies include Claude state and both override config folders.
Machine entries retain file order; a declared engine's verified X roots only add.
A broken declaration or roots call refuses rather than using machine data alone.

The lane's effective settings are that file merged with the user's own
settings (--setting-sources user) and any managed settings. This is the
intended trust boundary: user settings carry the guard hooks every session
runs, and the worktree's own .claude/settings*.json is not loaded, so a
repository cannot widen its lane. A user-level setting can still widen every
lane, because list keys merge across sources: sandbox.filesystem.allowWrite or
allowRead entries, Edit or Read allow rules, permissions.additionalDirectories,
sandbox.network.allowedDomains or WebFetch(domain:...) allow rules (github.com
stays denied whatever they say), sandbox.excludedCommands, and Bash allow
rules. Keep such entries out of user settings.

What the rendered sandbox enforces on shell commands and their children:
  writes   the three roots for a build lane, the hand-back dir alone for a review
           lane, plus the per-user temp dir Claude Code always allows;
           <lane-scratch>/dispatch, which holds each row's gate base, is denied
           even when the scratch sits under that temp dir, and for a build lane
           so are its results, lane-settings and locks folders
  reads    the home directory is denied except the three roots, the global git
           config (the home folder's .gitconfig, and config, ignore and attributes
           in its .config/git folder) and the files that config includes (see
           "Included git config" below).
           The commit identity does not depend on those reads: the launcher reads
           the seat's user.name and user.email once, outside the sandbox and with
           the worktree as cwd, and passes them to the lane as GIT_AUTHOR_NAME,
           GIT_AUTHOR_EMAIL, GIT_COMMITTER_NAME and GIT_COMMITTER_EMAIL, which
           override every config file. blockReadsOutsideWorkingDirectories also denies
           /Users, /home, /Volumes, /mnt and the other user-file roots, and makes the
           file tools refuse reads outside the roots. System paths such as /usr,
           /bin, /opt/homebrew and the temp dirs under /private/var stay readable.
  network  no host is reachable: allowedDomains is empty with strictAllowlist on,
           and github.com and *.github.com are denied outright, so git push and gh
           fail however they are spelled. Claude Code's own API traffic comes from
           the Claude Code process, outside the sandbox, so the lane still runs.
  startup  failIfUnavailable is on: if the sandbox cannot start, Claude Code exits
           instead of running commands unsandboxed.

Included git config: git fails outright on an included config file it cannot
open, so the include targets of the home .gitconfig and .config/git/config are added
to allowRead, after the entries above and each once. Both files are read without
following includes. The repository and worktree config are never consulted: a
build lane can write the git common dir, so an include planted there would widen
the next lane's reads. Every include.path and includeIf.<condition>.path value
counts, whatever the condition. An accepted target is written ~/... or absolute,
has no "." or ".." segment and no character a rule cannot carry, is a regular
file directly in the home directory with a name starting .gitconfig or directly
in the home directory's .config/git, has no symlink on its path that moves it
from there, and has no include entries of its own. Anything else refuses
claude_lane_git_include_unresolved. With no include entries the list is
unchanged.

Arguments (all paths absolute):
  worktree      toplevel of a linked git worktree; the lane runs there
  handback-dir  an existing <lane-scratch>/handback/<ID>-r<N> directory
  brief         a non-empty brief file inside handback-dir (symlinks are resolved) that
                the lane is told to read and follow. Reads outside the worktree, its git
                common dir and handback-dir are denied, so any read-only material the lane
                needs elsewhere must be copied into handback-dir or quoted in the brief.
  model         a full Claude model id such as claude-sonnet-5-5 (no alias)
  result        a new file directly in <lane-scratch>/results/ for the lane's JSON
                result. The lane's stderr goes to the same stem with .stderr.txt.
                Neither may exist yet: a relaunch takes a new result name, so an
                earlier attempt's output is never truncated.

The settings are written once to <lane-scratch>/lane-settings/<ID>-r<N>.json,
outside every writable root. A later launch reuses that file only when it is
byte-identical to what would be rendered now; otherwise it refuses.

Before the lane starts, the worktree is registered in
<lane-scratch>/lane-roots.tsv (format: scripts/lane_roots.py) and the
launcher prints LANE_WAIT_COMMAND=, the wait-lane command for this lane. When
the lane exits, its exit status is published to <ID>-<kind>-r<N>.done beside
the result, the same done file lane-launch.sh writes. A refusal before that
point writes no done file.

--dry-run prints the rendered settings, the writable roots, the git identity
environment and the exact claude argv, and writes nothing.

--check-model <model> only judges the id: it prints nothing and exits 0 for a
full model id, refuses claude_lane_model_unpinned for anything else, and
writes nothing.

--lock-fd N hands the launcher the caller's lock on the worktree: descriptor N
(3 or more) must be the regular file <lane-scratch>/locks/worktree-<first 24 hex
of the sha256 of the worktree's real path>.lock. The launcher keeps it until it
has written the done file. claude never gets it, so it cannot release the lock:
claude inherits only the three standard descriptors. A build lane only.
scripts/roll-dispatch.sh --claude-lane passes its worktree lock this way.

With --lock-fd the launcher also keeps a holder record beside the lock, the same
name ending .holder, so the worktree stays busy when the launcher is killed and
the lock goes with it. Exactly seven lines:
  roll-queue-holder/v1
  waiter=<the launcher's pid>
  gate=<claude's pid, or starting>
  pgid=<claude's process group, which is its pid, or starting>
  row=<id>
  round=<n>
  result=<the result path>
"starting" stands in both places from just before claude is started until its
pid is written. A launcher killed in between leaves that record, and it never
clears itself, because nothing says whether a claude was started: check that no
builder is working in the worktree, then remove the record by hand. Only the
launcher removes its own record, once claude's process group is gone. If that
group outlives claude by 10 seconds the record stays, stderr names the group, and
the worktree is busy until the group is gone. --dry-run writes no record.
Known limit: a process that left claude's group, such as a command in a session
of its own, is not counted, and can still write in the worktree when the next
lane starts there.

claude runs in a process group and session of its own, with or without
--lock-fd, so Ctrl-C reaches the launcher alone. On SIGTERM, SIGHUP, SIGINT or
SIGQUIT (the last two unless they were ignored when it started) the launcher
sends the group SIGTERM, then SIGKILL if it is still there after 10 seconds, and
exits 128 plus the signal's number. A signal that comes before claude is started
starts no claude.

Exit codes:
  0     the lane exited 0
  1     claude could not be started, or its pid could not be recorded and it
        was stopped
  2     usage or a named refusal (printed on stderr); nothing was launched
  69    the claude executable is missing
  128+N the launcher got signal N
  other the lane's own exit status

Refusals:
  claude_lane_usage                     wrong argument count, an unknown flag, or
                                        --lock-fd with --kind review
  claude_lane_model_unpinned            empty model, an alias, or not a full id
  claude_lane_lock_fd_invalid           --lock-fd is not the worktree's lock file, open
                                        on a descriptor of 3 or more
  claude_lane_holder_unwritable         the holder record could not be written: exit 2
                                        and nothing launched, or exit 1 when claude
                                        was started and its pid could not be recorded
  claude_lane_worktree_relative         worktree is not an absolute path
  claude_lane_worktree_missing          worktree is not an existing directory
  claude_lane_worktree_not_linked       not the toplevel of a linked worktree
  claude_lane_handback_relative         hand-back dir is not an absolute path
  claude_lane_handback_missing          hand-back dir is not an existing directory
  claude_lane_handback_shape            not <lane-scratch>/handback/<ID>-r<N>
  claude_lane_brief_relative            brief is not an absolute path
  claude_lane_brief_missing             brief is missing or empty
  claude_lane_brief_outside_handback    brief's resolved real path is not inside handback-dir
  claude_lane_result_relative           result is not an absolute path
  claude_lane_result_collision          result resolves to the brief, the settings file,
                                        the done file or the stderr file, compared
                                        without regard to letter case
  claude_lane_result_not_json           result name does not end in .json
  claude_lane_result_outside_results    result's resolved directory is not
                                        <lane-scratch>/results
  claude_lane_result_exists             the result or its .stderr.txt already exists
  claude_lane_git_identity_missing      user.name or user.email is empty for the worktree
  claude_lane_git_include_unresolved    a global git config file git cannot parse, or an
                                        include target outside the accepted forms
  claude_lane_path_unsafe               a root holds a character a rule cannot carry
  claude_lane_scratch_in_writable_root  the lane scratch sits inside the worktree or git dir
  claude_lane_settings_differs          the settings file exists with other content
  claude_lane_protected_paths_invalid  required machine protected-paths file is invalid
  claude_lane_lane_root_unregistered    the worktree could not be added to lane-roots.tsv
  claude_lane_base_record_missing       a build lane's row has no gate base record
  claude_lane_base_record_malformed     the record is not a regular file holding
                                        exactly one 40-hex id and a newline
  claude_lane_base_record_not_a_commit  the recorded id names no commit
  claude_lane_base_record_not_ancestor  the recorded id is not an ancestor of HEAD
  claude_lane_base_record_unconfined    the record would land inside the worktree,
                                        git common dir or hand-back dir
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, SCRIPT_DIR)

import lane_roots  # noqa: E402
import lane_engine  # noqa: E402
import lane_engine_identity  # noqa: E402

sys.path.insert(0, os.path.join(SCRIPT_DIR, "..", "skills", "_lib"))
import overrides  # noqa: E402

KINDS = ("build", "review")
WAIT_DEADLINE_SECONDS = 3600
# How long a stopped group has to end after SIGTERM, and then after SIGKILL.
GROUP_TERM_SECONDS = 10
GROUP_KILL_SECONDS = 5
# How long the group may outlive a claude that ended by itself.
GROUP_LINGER_SECONDS = 10
MODEL_RE = re.compile(r"\Aclaude-[a-z]+(?:-[0-9][0-9a-z.]*)+\Z")
HANDBACK_RE = re.compile(r"\A([A-Za-z0-9_.-]+)-r([1-9][0-9]*)\Z")
# Characters a permission rule path can carry literally: no glob, quote,
# parenthesis, whitespace or control character.
SAFE_PATH_RE = re.compile(r"\A/[A-Za-z0-9._/+@-]*\Z")
PROMPT = "Read the brief at {brief} in full and carry it out exactly. It is your whole task."
# Under the home-directory read deny, these are the files Claude Code itself
# re-opens for git; git_include_reads() adds the files they include. The commit
# identity does not rely on either: it travels in the lane's environment
# (GIT_IDENTITY_ENV), which overrides every config file.
GIT_CONFIG_READS = ("~" + "/.gitconfig", "~" + "/.config/git/config", "~" + "/.config/git/ignore",
                    "~" + "/.config/git/attributes")
# An include entry's key as `git config --list` prints it: include.path or
# includeif.<condition>.path (section and variable names arrive lowercased).
GIT_INCLUDE_KEY_RE = re.compile(r"\Ainclude(?:if\..*)?\.path\Z")
# Each git config key the lane's identity comes from, and the environment
# variables that carry its value into the lane.
GIT_IDENTITY_ENV = {
    "user.name": ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"),
    "user.email": ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"),
}
# Denied even if a user-level allow rule names them, so push and gh fail.
DENIED_DOMAINS = ("github.com", "*.github.com")
# scripts/row_base.py exit status -> refusal reason.
BASE_RECORD_REFUSALS = {3: "missing", 4: "malformed", 5: "not_a_commit", 6: "not_ancestor", 7: "unconfined"}


class Refused(Exception):
    """A named refusal; nothing is launched."""


def usage() -> str:
    return __doc__.split("\n\n", 2)[1]


def _is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def protected_edit_paths() -> list[str]:
    """Required machine data plus verified adapter additions; never a default."""
    path = overrides.toolkit_override_path("lane-protected-paths.json")
    token = "claude_lane_protected_paths_invalid"
    try:
        # Nonblocking open plus fstat refuses special files without hanging on a FIFO.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("not a regular file")
            document = lane_engine_identity._json_object(stream.read(), token)
        if set(document) != {"schema", "deny_edit"} or document["schema"] != "lane-protected-paths/v1":
            raise ValueError("expected exactly schema lane-protected-paths/v1 and deny_edit")
        paths = document["deny_edit"]
        if not isinstance(paths, list) or any(
            not lane_engine_identity.valid_edit_root(root, home_relative=True) for root in paths
        ) or len(set(paths)) != len(paths):
            raise ValueError("deny_edit must be unique absolute or ~/ paths with safe non-dot segments")
    except (OSError, ValueError) as exc:
        raise Refused(token, "%s: %s" % (path, exc)) from None

    try:
        if lane_engine.read_declaration() is None:
            lane_engine.allow_claude_only()
            engine_paths = []
        else:
            engine_paths = lane_engine_identity.engine_call("X", "roots", {})["roots"]
    except (lane_engine.Refusal, lane_engine_identity.Refusal) as exc:
        raise Refused(exc.token, exc.detail) from None

    combined = ["~" + "/.claude", *paths]
    seen = {os.path.expanduser(root) for root in combined}
    for root in engine_paths:
        if root not in seen:
            combined.append(root)
            seen.add(root)
    for folder in (overrides.toolkit_config_dir(), overrides.previous_toolkit_config_dir()):
        root = os.fspath(folder)
        if not SAFE_PATH_RE.fullmatch(root):
            raise Refused(token, "%s: unsafe config folder %s" % (path, root))
        combined.append(root)
    return combined


def _include_refused(config: str, why: str) -> Refused:
    return Refused("claude_lane_git_include_unresolved", "%s: %s" % (config, why))


def _git_include_values(path: str) -> list[str]:
    """The include values one config file holds; "" for a key with no value."""
    # This git process gets no global, system or repository config of its own,
    # so it opens the named file and follows nothing.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    read = subprocess.run(
        ["git", "config", "--file", path, "--no-includes", "--null", "--list"],
        cwd="/",
        env={**env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    if read.returncode != 0:
        raise _include_refused(path, "git cannot parse it")
    entries = (entry.partition("\n") for entry in os.fsdecode(read.stdout).split("\0"))
    return [value for key, _, value in entries if GIT_INCLUDE_KEY_RE.match(key)]


def _accepted_include(value: str, home: str) -> str:
    """The file an include value names; ValueError says which rule it breaks."""
    if not value.startswith(("~/", "/")):
        raise ValueError("not written ~/ or absolute")
    if {".", ".."} & set(value.split("/")):
        raise ValueError("a . or .. segment")
    path = home + value[1:] if value.startswith("~") else value
    if not SAFE_PATH_RE.match(path):
        raise ValueError("a character a rule cannot carry")
    parent, name = os.path.split(path)
    if parent == home and name.startswith(".gitconfig"):
        place = (name,)
    elif parent == os.path.join(home, ".config", "git"):
        place = (".config", "git", name)
    else:
        raise ValueError("neither ~" + "/.gitconfig* nor a file in ~" + "/.config/git")
    # Only the home directory's own path may pass through a symlink.
    if os.path.realpath(path) != os.path.join(os.path.realpath(home), *place):
        raise ValueError("a symlink moves it")
    # Checked before git opens it, so a FIFO cannot hang the launch.
    if not os.path.isfile(path):
        raise ValueError("not an existing regular file")
    if _git_include_values(path):
        raise ValueError("it has include entries of its own")
    return os.path.join(parent, name)


def git_include_reads() -> list[str]:
    """The include targets of the global git config files, each once, in file order.

    Never the repository or worktree config: a build lane can write the git
    common dir, so an include planted there would widen the next lane's reads.
    """
    home = os.path.expanduser("~")
    targets: dict[str, None] = {}
    for config in (os.path.join(home, ".gitconfig"), os.path.join(home, ".config", "git", "config")):
        if not os.path.lexists(config):
            continue
        if not os.path.isfile(config):
            raise _include_refused(config, "not a regular file")
        for value in _git_include_values(config):
            try:
                targets[_accepted_include(value, home)] = None
            except ValueError as exc:
                raise _include_refused(config, "include path %r: %s" % (value, exc)) from None
    return list(targets)


def render_settings(worktree: str, git_common: str, handback: str, kind: str, include_reads: list[str]) -> str:
    """Render only after required machine data and any declared engine validate."""
    roots = (worktree, git_common, handback)
    # <lane-scratch>/dispatch holds each row's gate base (scripts/roll-dispatch.sh);
    # the per-user temp dir is always writable and a scratch can sit under it.
    scratch = os.path.dirname(os.path.dirname(handback))
    dispatch = os.path.join(scratch, "dispatch")
    # A build lane is denied these too: with the scratch under the temp dir it
    # could otherwise plant another lane's result, settings or lock.
    others = [os.path.join(scratch, name) for name in ("results", "lane-settings", "locks")]
    protected = protected_edit_paths()
    settings = {
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "filesystem": {
                "denyRead": ["~/"],
                "allowRead": [*roots, *GIT_CONFIG_READS, *include_reads],
                "denyWrite": [dispatch],
            },
            "network": {
                "allowedDomains": [],
                "deniedDomains": list(DENIED_DOMAINS),
                "strictAllowlist": True,
            },
        },
        "permissions": {
            "defaultMode": "acceptEdits",
            "blockReadsOutsideWorkingDirectories": True,
            "additionalDirectories": [git_common, handback],
            "allow": ["Edit(/%s/**)" % root for root in roots],
            "deny": [
                *["Edit(%s/**)" % (root if root.startswith("~/") else "/" + root) for root in protected],
                "Edit(/%s/**)" % dispatch,
                "Bash(git push:*)",
                "Bash(gh:*)",
            ],
        },
    }
    if kind == "review":
        # A review lane writes only the hand-back dir: the worktree and the git
        # common dir are write-denied and the file-writing tools are denied (the
        # review runner's own Claude lane shape). It still reads both.
        settings["sandbox"]["filesystem"]["denyWrite"] = [dispatch, worktree, git_common]
        settings["permissions"]["allow"] = ["Edit(/%s/**)" % handback]
        settings["permissions"]["deny"] += ["Edit", "Write", "NotebookEdit"]
    else:
        # A builder never starts sub-agents, so the Agent tool is denied by name.
        settings["sandbox"]["filesystem"]["denyWrite"] += others
        deny = settings["permissions"]["deny"]
        after_dispatch = deny.index("Edit(/%s/**)" % dispatch) + 1
        deny[after_dispatch:after_dispatch] = [*("Edit(/%s/**)" % folder for folder in others), "Agent"]
    return json.dumps(settings, indent=2) + "\n"


def git_identity_env(worktree: str) -> dict[str, str]:
    """The four git identity variables, read once from the worktree's config chain.

    Read with the worktree as cwd, outside the sandbox, so a repo-local value or
    a file that the home folder's .gitconfig includes is honored. An empty name
    or email is refused by name before anything is launched: the lane must never
    commit as git's user@host fallback.
    """
    env: dict[str, str] = {}
    for key, names in GIT_IDENTITY_ENV.items():
        read = subprocess.run(
            ["git", "-C", worktree, "config", "--get", key],
            capture_output=True,
            text=True,
        )
        value = read.stdout.rstrip("\r\n") if read.returncode == 0 else ""
        if not value.strip():
            raise Refused("claude_lane_git_identity_missing", "%s is empty for %s" % (key, worktree))
        for name in names:
            env[name] = value
    return env


def _require_base_record(scratch: str, row: str, roots: tuple[str, str, str]) -> None:
    """Refuse a build lane whose row has no valid gate base record; never write it."""
    record = os.path.join(scratch, "dispatch", "%s.base" % row)
    root_args = [arg for root in roots for arg in ("--root", root)]
    done = subprocess.run(
        [sys.executable, "-I", os.path.join(SCRIPT_DIR, "row_base.py"), "read",
         "--record", record, "--scratch", scratch, *root_args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        reason = BASE_RECORD_REFUSALS.get(done.returncode, "malformed")
        raise Refused("claude_lane_base_record_%s" % reason, record)


def claude_argv(model: str, settings_path: str, brief: str) -> list[str]:
    return [
        "claude",
        "-p",
        "--model",
        model,
        "--settings",
        settings_path,
        "--setting-sources",
        "user",
        "--permission-prompts",
        "none",
        "--output-format",
        "json",
        PROMPT.format(brief=brief),
    ]


def _lock_fd(value: str) -> int:
    """The caller's descriptor number; _holder_path says whether it is the lock.

    A standard descriptor is refused: those are the launcher's own input and output.
    """
    try:
        if not re.fullmatch(r"[0-9]+", value) or int(value) < 3:
            raise ValueError("not a descriptor number of 3 or more")
        return int(value)
    except ValueError as exc:
        raise Refused("claude_lane_lock_fd_invalid", "%r: %s" % (value, exc)) from None


def _holder_path(lock_fd: int, scratch: str, worktree: str) -> str:
    """The holder record's path, once lock_fd is the worktree's own lock file.

    The names are those scripts/roll-dispatch.sh and scripts/roll-queue.sh use.
    """
    stem = os.path.join(scratch, "locks", "worktree-" + hashlib.sha256(os.fsencode(worktree)).hexdigest()[:24])
    try:
        held, at = os.fstat(lock_fd), os.lstat(stem + ".lock")
        if not stat.S_ISREG(at.st_mode) or (held.st_dev, held.st_ino) != (at.st_dev, at.st_ino):
            raise ValueError("not the regular file at that path")
    except (OSError, OverflowError, ValueError) as exc:
        raise Refused("claude_lane_lock_fd_invalid", "%d, for %s.lock: %s" % (lock_fd, stem, exc)) from None
    return stem + ".holder"


def _parse(argv: list[str]) -> tuple[bool, str, int | None, list[str]]:
    dry_run = False
    kind = "build"
    lock_fd: int | None = None
    pos: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--dry-run":
            dry_run = True
            i += 1
        elif arg == "--kind":
            if i + 1 >= len(argv) or argv[i + 1] not in KINDS:
                raise Refused("claude_lane_usage")
            kind = argv[i + 1]
            i += 2
        elif arg == "--lock-fd":
            if i + 1 >= len(argv) or lock_fd is not None:
                raise Refused("claude_lane_usage")
            lock_fd = _lock_fd(argv[i + 1])
            i += 2
        elif arg == "--":
            pos.extend(argv[i + 1 :])
            break
        elif arg.startswith("-"):
            raise Refused("claude_lane_usage")
        else:
            pos.append(arg)
            i += 1
    # A review lane is not denied the locks folder, so it never runs under a lock there.
    if len(pos) != 5 or (lock_fd is not None and kind == "review"):
        raise Refused("claude_lane_usage")
    return dry_run, kind, lock_fd, pos


def _check_model(model: str) -> None:
    if not MODEL_RE.match(model):
        raise Refused("claude_lane_model_unpinned")


def plan(argv: list[str]) -> dict:
    """Validate the arguments and compute everything the launch needs."""
    dry_run, kind, lock_fd, (worktree, handback, brief, model, result) = _parse(argv)

    _check_model(model)

    if not os.path.isabs(worktree):
        raise Refused("claude_lane_worktree_relative")
    if not os.path.isdir(worktree):
        raise Refused("claude_lane_worktree_missing")
    worktree = os.path.realpath(worktree)
    # Before the first git call on the worktree: git follows these includes
    # itself, so a bad one would otherwise surface under another refusal.
    include_reads = git_include_reads()
    try:
        lane_roots.resolve_repo(worktree)
    except lane_roots.Refused as exc:
        raise Refused("claude_lane_worktree_not_linked", str(exc)) from None
    common = subprocess.run(
        ["git", "-C", worktree, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
    )
    if common.returncode != 0 or not common.stdout.strip():
        raise Refused("claude_lane_worktree_not_linked")
    git_common = os.path.realpath(common.stdout.strip())

    if not os.path.isabs(handback):
        raise Refused("claude_lane_handback_relative")
    if not os.path.isdir(handback):
        raise Refused("claude_lane_handback_missing")
    handback = os.path.realpath(handback)
    match = HANDBACK_RE.match(os.path.basename(handback))
    parent = os.path.dirname(handback)
    if match is None or os.path.basename(parent) != "handback":
        raise Refused("claude_lane_handback_shape")
    row, round_n = match.group(1), match.group(2)
    scratch = os.path.dirname(parent)
    holder_path = None if lock_fd is None else _holder_path(lock_fd, scratch, worktree)

    if not os.path.isabs(brief):
        raise Refused("claude_lane_brief_relative")
    if not os.path.isfile(brief) or os.path.getsize(brief) == 0:
        raise Refused("claude_lane_brief_missing")
    # The lane can read only inside its roots, and the hand-back dir is the one
    # root a brief can sit in; resolve symlinks so a link cannot point outside.
    if not _is_within(os.path.realpath(brief), handback):
        raise Refused("claude_lane_brief_outside_handback", brief)

    if not os.path.isabs(result):
        raise Refused("claude_lane_result_relative")

    for root in (worktree, git_common, handback):
        if not SAFE_PATH_RE.match(root):
            raise Refused("claude_lane_path_unsafe", root)

    if _is_within(scratch, worktree) or _is_within(scratch, git_common):
        raise Refused("claude_lane_scratch_in_writable_root")

    settings_path = os.path.join(scratch, "lane-settings", "%s-r%s.json" % (row, round_n))
    # Resolve the result's directory so a symlink cannot steer the write, then
    # keep every output the launcher opens inside <scratch>/results.
    result = os.path.normpath(result)
    result = os.path.join(os.path.realpath(os.path.dirname(result)), os.path.basename(result))
    done_path = os.path.join(os.path.dirname(result), "%s-%s-r%s.done" % (row, kind, round_n))
    result_stem = result[: -len(".json")] if result.endswith(".json") else result
    stderr_path = result_stem + ".stderr.txt"
    # A case-insensitive filesystem (the macOS default) makes names that differ
    # only in letter case the same file, so compare case-folded real paths.
    protected = {os.path.realpath(path).casefold() for path in (brief, settings_path, done_path, stderr_path)}
    if os.path.realpath(result).casefold() in protected:
        raise Refused("claude_lane_result_collision", result)
    if not os.path.basename(result).endswith(".json"):
        raise Refused("claude_lane_result_not_json", result)
    if os.path.dirname(result) != os.path.join(scratch, "results"):
        raise Refused("claude_lane_result_outside_results", result)
    if os.path.lexists(result) or os.path.lexists(stderr_path):
        raise Refused("claude_lane_result_exists", result)

    if kind == "build":
        _require_base_record(scratch, row, (worktree, git_common, handback))

    identity_env = git_identity_env(worktree)

    rendered = render_settings(worktree, git_common, handback, kind, include_reads)
    if os.path.lexists(settings_path):
        try:
            with open(settings_path, encoding="utf-8") as stream:
                existing = stream.read()
        except (OSError, UnicodeDecodeError):
            existing = None
        if existing != rendered:
            raise Refused("claude_lane_settings_differs", settings_path)

    lane_ref = "%s:%s:r%s" % (row, kind, round_n)
    wait_command = shlex.join(
        [
            os.path.join(SCRIPT_DIR, "wait-lane"),
            "--scratch",
            scratch,
            "--result",
            "%s=%s" % (lane_ref, result),
            "--deadline",
            str(WAIT_DEADLINE_SECONDS),
            lane_ref,
        ]
    )
    return {
        "dry_run": dry_run,
        "kind": kind,
        "row": row,
        "round": round_n,
        "lock_fd": lock_fd,
        "holder_path": holder_path,
        "worktree": worktree,
        "git_common": git_common,
        "handback": handback,
        "scratch": scratch,
        "brief": brief,
        "model": model,
        "result": result,
        "stderr_path": stderr_path,
        "done_path": done_path,
        "settings_path": settings_path,
        "settings": rendered,
        "wait_command": wait_command,
        "argv": claude_argv(model, settings_path, brief),
        "env": identity_env,
    }


def _write_settings(path: str, content: str) -> None:
    """Create the settings file once; an existing file must match exactly."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".settings.", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
        try:
            os.link(tmp, path)
        except FileExistsError:
            with open(path, encoding="utf-8") as stream:
                if stream.read() != content:
                    raise Refused("claude_lane_settings_differs", path) from None
    finally:
        os.unlink(tmp)


def _publish_done(done_path: str, rc: int) -> None:
    try:
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(done_path) + ".tmp.", dir=os.path.dirname(done_path))
    except OSError:
        return
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write("%d\n" % rc)
        os.replace(tmp, done_path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _write_holder(p: dict, builder: int | None) -> tuple[int, int]:
    """Put this launch's holder record in place; returns its device and inode.

    builder is claude's pid, or None before the start, when both its places read
    "starting": no reader accepts that word, so an unfinished record means busy.
    """
    gate = "starting" if builder is None else str(builder)
    tmp = None
    try:
        text = "roll-queue-holder/v1\nwaiter=%d\ngate=%s\npgid=%s\nrow=%s\nround=%s\nresult=%s\n" % (
            os.getpid(), gate, gate, p["row"], p["round"], p["result"])
        data = text.encode("utf-8")
        if data.count(b"\n") != 7 or b"\r" in data or len(data) > 65536:
            raise ValueError("a field holds a line break, or the record is too long")
        fd, tmp = tempfile.mkstemp(prefix=".holder.", dir=os.path.dirname(p["holder_path"]))
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            made = os.fstat(stream.fileno())
        os.replace(tmp, p["holder_path"])
    except (OSError, ValueError) as exc:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise Refused("claude_lane_holder_unwritable", "%s: %s" % (p["holder_path"], exc)) from None
    return made.st_dev, made.st_ino


def _drop_holder(p: dict, made: tuple[int, int] | None) -> None:
    """Remove the holder record, only while its path holds the file this launch wrote."""
    if made is None:
        return
    try:
        at = os.lstat(p["holder_path"])
        if (at.st_dev, at.st_ino) == made:
            os.unlink(p["holder_path"])
    except FileNotFoundError:
        pass
    except OSError as exc:
        print("claude-lane: the holder record could not be removed: %s" % exc, file=sys.stderr)


def _group_gone(proc: subprocess.Popen, seconds: float, noted: list[int] | None = None) -> bool:
    """Whether claude's process group is gone within that time; a noted signal ends the wait.

    Only "no such process" means gone. The launcher reaps claude meanwhile: an
    unreaped child keeps its group from reading as gone.
    """
    deadline = time.monotonic() + seconds
    while True:
        proc.poll()
        try:
            os.killpg(proc.pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            pass
        if noted or time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _end_group(proc: subprocess.Popen) -> bool:
    """End claude's process group; whether it is gone. Later signals do not cut it short."""
    for signum, seconds in ((signal.SIGTERM, GROUP_TERM_SECONDS), (signal.SIGKILL, GROUP_KILL_SECONDS)):
        if _group_gone(proc, 0):
            return True
        try:
            os.killpg(proc.pid, signum)
        except OSError:
            pass
        if _group_gone(proc, seconds):
            return True
    return False


def _no_child() -> bool:
    try:
        os.waitpid(-1, os.WNOHANG)
    except ChildProcessError:
        return True
    return False


def _print_receipt(p: dict) -> None:
    print("HANDBACK_DIR=%s" % p["handback"])
    print("LANE_DONE_PATH=%s" % p["done_path"])
    print("LANE_WAIT_COMMAND=%s" % p["wait_command"])
    print("LANE_RESULT_PATH=%s" % p["result"])
    print("CLAUDE_LANE_SETTINGS_PATH=%s" % p["settings_path"])
    writable = (p["handback"],) if p["kind"] == "review" else (p["worktree"], p["git_common"], p["handback"])
    for root in writable:
        print("CLAUDE_LANE_WRITABLE_ROOT=%s" % root)


def run(argv: list[str]) -> int:
    if argv and argv[0] == "--check-model":
        if len(argv) != 2:
            raise Refused("claude_lane_usage")
        _check_model(argv[1])
        return 0
    p = plan(argv)
    if p["dry_run"]:
        _print_receipt(p)
        print("DRY-RUN cwd %s" % shlex.quote(p["worktree"]))
        for name in sorted(p["env"]):
            print("DRY-RUN env %s" % shlex.quote("%s=%s" % (name, p["env"][name])))
        print("DRY-RUN %s" % shlex.join(p["argv"]))
        print("DRY-RUN settings")
        sys.stdout.write(p["settings"])
        return 0

    if shutil.which("claude") is None:
        print("claude_lane_claude_missing", file=sys.stderr)
        return 69
    _write_settings(p["settings_path"], p["settings"])
    branch = subprocess.run(
        ["git", "-C", p["worktree"], "symbolic-ref", "--short", "-q", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip() or "(detached)"
    try:
        lane_roots.register(p["scratch"], p["worktree"], branch)
    except (ValueError, OSError) as exc:
        raise Refused("claude_lane_lane_root_unregistered", str(exc)) from None
    return _launch(p)


def _create_outputs(p: dict) -> tuple:
    os.makedirs(os.path.dirname(p["result"]), exist_ok=True)
    # Create both outputs exclusively: an existing file is refused, never truncated.
    out = err = None
    try:
        out = open(p["result"], "xb")
        err = open(p["stderr_path"], "xb")
    except FileExistsError:
        if out is not None:
            out.close()
            os.unlink(p["result"])
        raise Refused("claude_lane_result_exists", p["result"]) from None
    try:
        os.unlink(p["done_path"])
    except FileNotFoundError:
        pass
    return out, err


def _launch(p: dict) -> int:
    """Start claude, wait for it, and account for it in the holder record.

    The lock descriptor stays open until this process ends, after the done file.
    """
    # A handler only notes its signal, so none interrupts the start or a write of
    # the record. Blocking them instead would hand claude the blocked mask.
    noted: list[int] = []
    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT):
        if signum in (signal.SIGTERM, signal.SIGHUP) or signal.getsignal(signum) != signal.SIG_IGN:
            signal.signal(signum, lambda number, _frame: noted.append(number))
    made = None
    if p["lock_fd"] is not None:
        os.set_inheritable(p["lock_fd"], False)
        made = _write_holder(p, None)
    try:
        out, err = _create_outputs(p)
        _print_receipt(p)
        sys.stdout.flush()
    except BaseException:
        _drop_holder(p, made)
        raise

    rc = 1
    try:
        with out, err:
            if noted:
                _drop_holder(p, made)
                rc = 128 + noted[0]
                return rc
            # The seat's environment, plus the git identity read for the worktree:
            # these variables override every config file, so the lane commits as
            # the seat without a read the sandbox denies.
            try:
                proc = subprocess.Popen(
                    p["argv"],
                    cwd=p["worktree"],
                    env={**os.environ, **p["env"]},
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                )
            except BaseException as exc:
                # An OSError means no claude runs. After anything else the record
                # goes only when no process was made.
                if isinstance(exc, OSError) or _no_child():
                    _drop_holder(p, made)
                raise
        unrecorded = None
        if made is not None:
            try:
                made = _write_holder(p, proc.pid)
            except Refused as exc:
                unrecorded = exc
        while unrecorded is None and not noted and proc.poll() is None:
            time.sleep(0.1)
        gone = made is None
        if unrecorded is None and not noted and made is not None:
            gone = _group_gone(proc, GROUP_LINGER_SECONDS, noted)
        if unrecorded is not None or noted:
            gone = _end_group(proc)
        if unrecorded is None:
            rc = 128 + noted[0] if noted else proc.returncode
        if gone:
            _drop_holder(p, made)
        else:
            print("claude-lane: process group %d is still there after claude ended or was stopped%s" % (
                proc.pid, "" if made is None else "; the holder record stays: " + p["holder_path"]), file=sys.stderr)
        if unrecorded is not None:
            print("%s\n  %s" % unrecorded.args, file=sys.stderr)
    finally:
        _publish_done(p["done_path"], rc)
    return rc


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("-h", "--help"):
        print(usage())
        return 0
    try:
        return run(argv)
    except Refused as exc:
        print(exc.args[0], file=sys.stderr)
        if len(exc.args) > 1:
            print("  %s" % exc.args[1], file=sys.stderr)
        if exc.args[0] == "claude_lane_usage":
            print(usage(), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
