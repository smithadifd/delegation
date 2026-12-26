"""close ITEM|--no-worked-rows OPTIONS: delegate CLOSE or print a manual close.

Only the manual route interprets OPTIONS. Record the debt before printing so
interruption can be retried with the same packet and the same note key.
"""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/_lib"))
import overrides  # noqa: E402

DECLARATION = "session-launch.json"
EMPTY = "--no-worked-rows"
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
REQUIRED = ("--harness", "--model", "--name", "--brief", "--scratch")
OPTIONS = {*REQUIRED, "--effort", "--cwd", "--worktree"}


class Usage(ValueError):
    """The argument names the offending or missing option."""


def launcher_path() -> str | None:
    config = overrides.load_toolkit_overrides(DECLARATION, {"launcher": None})
    if config.keys() != {"launcher"}:
        raise overrides.OverrideError("unknown key")
    launcher = config["launcher"]
    if launcher is None:
        # The shared loader merges sparse objects; only absence or explicit
        # null may select the manual route, not a present empty object.
        raw = overrides.read_json_object(overrides.toolkit_override_path(DECLARATION), missing_ok=True)
        if raw is not None and raw != {"launcher": None}:
            raise overrides.OverrideError("expected launcher")
        return None
    if not isinstance(launcher, str) or not os.path.isabs(launcher) or "\0" in launcher:
        raise overrides.OverrideError("launcher must be an absolute path")
    if not os.path.isfile(launcher) or not os.access(launcher, os.X_OK):
        raise overrides.OverrideError("launcher must be an executable regular file")
    return launcher


def parse_options(words: list[str]) -> dict[str, str]:
    values = {}
    for i in range(0, len(words), 2):
        flag = words[i]
        if flag not in OPTIONS or flag in values or i + 1 == len(words):
            raise Usage(flag)
        value = words[i + 1]
        if not value or value.startswith("--") or CONTROL.search(value):
            raise Usage(flag)
        values[flag] = value
    for flag in REQUIRED:
        if flag not in values:
            raise Usage(flag)
    if values["--harness"] != "claude":
        raise Usage("--harness")
    if ("--cwd" in values) == ("--worktree" in values):
        raise Usage("--worktree" if "--cwd" in values else "--cwd")
    for flag in ("--brief", "--scratch", "--cwd"):
        if flag in values and not os.path.isabs(values[flag]):
            raise Usage(flag)
    return values


def packet_id(brief: str, worked: bool) -> str | None:
    try:
        with open(brief, "rb", opener=lambda path, flags: os.open(path, flags | os.O_NONBLOCK)) as packet:
            if not stat.S_ISREG(os.fstat(packet.fileno()).st_mode):
                raise Usage("--brief")
            if worked:
                return hashlib.file_digest(packet, "sha256").hexdigest()[:16]
    except OSError:
        raise Usage("--brief") from None
    return None


def manual_close(item: str, words: list[str]) -> int:
    values = parse_options(words)
    commands = []
    if "--worktree" in values:
        repo, _, folder = values["--worktree"].partition(":")
        if not os.path.isabs(repo) or not os.path.isabs(folder):
            raise Usage("--worktree")
        if not os.path.exists(folder):
            commands.append(["git", "-C", repo, "worktree", "add", "-b", Path(folder).name, folder, "origin/main"])
    else:
        folder = values["--cwd"]
    commands.append(["cd", folder])
    claude = ["claude", "--model", values["--model"], "--name", values["--name"]]
    if "--effort" in values:
        claude.extend(["--effort", values["--effort"]])
    brief, scratch = values["--brief"], values["--scratch"]
    packet = packet_id(brief, item != EMPTY)
    prompt = (f"Read {ROOT}/skills/session-handoff/SKILL.md in full and run that skill with --write. "
              f"Packet: {brief}. Shared scratch: {scratch}.")
    recorded = True
    if packet is not None:
        db = os.environ.get("LEDGER_DB", "")
        if not os.path.isabs(db) or CONTROL.search(db) or not os.path.isfile(db):
            print("session_launch_no_ledger", file=sys.stderr)
            return 2
        note = [str(ROOT / "scripts/row-item.sh"), "note", item, "--key"]
        clear = ["bash", *note, f"close-done:{packet}", f"close done: packet={packet}",
                 "--db", db, "--harness", "claude-code", "--agent", "close"]
        prompt += " Only after its delivery has succeeded and done.txt is written, run: " + shlex.join(clear)
        owed = [*note, f"close-owed:{packet}", f"close owed: packet={brief} scratch={scratch} dir={folder}",
                "--db", db, "--harness", "session-launch", "--agent", "close-socket"]
        try:
            recorded = subprocess.run(owed, stdout=subprocess.DEVNULL).returncode == 0
        except OSError as exc:
            print(exc, file=sys.stderr)
            recorded = False
    commands.append([*claude, prompt])
    print(" && ".join(shlex.join(command) for command in commands))
    if not recorded:
        print(f"session_launch_not_recorded {item}", file=sys.stderr)
        return 3
    return 0


def main(argv: list[str]) -> int:
    try:
        if len(argv) < 2 or argv[0] != "close":
            raise Usage()
        item, options = argv[1], argv[2:]
        if item != EMPTY and (not item or item.startswith("-") or CONTROL.search(item)):
            raise Usage()
        if options and not options[0].startswith("--"):
            raise Usage()
        if EMPTY in options or any(word.partition("=")[0] == "--kind" for word in options):
            raise Usage()
        try:
            launcher = launcher_path()
            if launcher is not None:
                os.execv(launcher, [launcher, "launch", "--kind", "CLOSE", *options])
        except (OSError, ValueError, RecursionError) as exc:
            print("session_launch_declaration_invalid", exc, file=sys.stderr)
            return 2
        return manual_close(item, options)
    except Usage as exc:
        print("session_launch_usage", *exc.args, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
