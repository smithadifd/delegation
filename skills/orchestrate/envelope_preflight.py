#!/usr/bin/env python3
"""Measure a lane's writable roots and process access before dispatch (stdlib only).

Templates use confinement_probe's single quoted command argument. A stdout
heartbeat proves successful execution without requiring another writable root.
A wrapper refusal is ``no``; launch failures, missing success heartbeats, and
cleanup failures are ``error``.

``--harness sh`` is the only built-in template, and every other harness value is
refused. A lane with its own shell passes ``--command-template``; the caller's
environment reaches every probe unchanged.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import uuid

from confinement_probe import _render_command

PROBES = ("worktree_write", "common_dir_write", "process_inspect", "scratch_write")
DENIED = {
    "worktree_write": "This envelope cannot build; stop and report the envelope line.",
    "common_dir_write": "Commit is refused by this envelope: leave your changes staged with `git add` and say so in the hand-back; the driver commits.",
    "process_inspect": "Process tables are unavailable here: do not assert on `ps`/`pgrep`; report a missing process check as an envelope fact, not a defect.",
    "scratch_write": "Write scratch files only under the worktree.",
}
ALLOWED = {
    "worktree_write": "The worktree is writable; build here.",
    "common_dir_write": "The git common directory is writable; commits are permitted by this envelope.",
    "process_inspect": "Process tables are available for process checks.",
    "scratch_write": "The measured scratch directory is writable.",
}
ALL_YES = "All four capabilities are available: worktree writes, git common-directory writes, process inspection, and scratch writes."


def _resolve_template(harness: str | None, override: str | None) -> str:
    if override is not None:
        return override
    if harness == "sh":
        return "sh -c {command}"
    raise ValueError(f"unsupported harness {harness!r}: use --harness sh or --command-template")


def _write_command(root: Path | None) -> str:
    directory = shlex.quote(str(root)) if root is not None else '"${TMPDIR:-/tmp}"'
    # mktemp owns the filename exclusively. Install cleanup before creation;
    # preserve failures and reserve 125 for unsuccessful cleanup.
    return (
        "probe_file=\n"
        "cleanup() {\n"
        "  probe_status=$?\n"
        '  if [ -n "$probe_file" ]; then rm -f -- "$probe_file" || exit 125; fi\n'
        '  exit "$probe_status"\n'
        "}\n"
        "trap cleanup EXIT\n"
        "trap 'exit 1' HUP INT TERM\n"
        f"probe_file=$(mktemp {directory}/.envelope-probe.XXXXXXXXXX) || exit 1\n"
        'rm -f -- "$probe_file" || exit 125\n'
        "probe_file=\n"
    )


def _attempt(name: str, template: str, command: str, env: dict[str, str],
             worktree: Path) -> str:
    heartbeat = f"envelope-complete-{uuid.uuid4().hex}"
    command += f"\nprintf '%s\\n' {shlex.quote(heartbeat)}\n"
    try:
        completed = subprocess.run(_render_command(template, command), env=env,
                                   cwd=worktree, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, check=False)
        if completed.returncode == 125 or completed.returncode < 0:
            raise ValueError(f"cleanup or signal failure ({completed.returncode})")
        if completed.returncode != 0:
            return "no"
        if heartbeat not in completed.stdout.splitlines():
            raise ValueError("success heartbeat absent")
        return "yes"
    except (OSError, ValueError) as error:
        print(f"envelope_preflight_{name}: {error}", file=sys.stderr)
        return "error"


def render_brief(results: dict[str, str]) -> str:
    if all(results[name] == "yes" for name in PROBES):
        sentences = [ALL_YES]
    else:
        sentences = [ALLOWED[name] if results[name] == "yes" else DENIED[name]
                     if results[name] == "no" else
                     f"The {name} measurement failed; stop and report the envelope line."
                     for name in PROBES]
    return "## Envelope (measured)\n\n" + " ".join(sentences)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", type=Path, required=True)
    templates = parser.add_mutually_exclusive_group(required=True)
    templates.add_argument("--command-template")
    templates.add_argument("--harness", choices=("sh",))
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--render-brief", action="store_true")
    args = parser.parse_args()
    worktree = args.worktree.resolve()
    scratch = args.scratch.resolve() if args.scratch else None
    if scratch is not None and not scratch.is_dir():
        # A missing scratch root is a setup failure of this run, not a sandbox denial.
        print(f"envelope_preflight_scratch_write: --scratch is not a directory: {scratch}", file=sys.stderr)
        return 2
    try:
        template = _resolve_template(args.harness, args.command_template)
        _render_command(template, ":")
    except ValueError as error:
        print(f"envelope_preflight_worktree_write: {error}", file=sys.stderr)
        return 2
    try:
        common_text = subprocess.run(
            ["git", "-C", str(worktree), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        common_dir = (worktree / common_text).resolve()
    except (OSError, subprocess.SubprocessError) as error:
        print(f"envelope_preflight_common_dir_write: {error}", file=sys.stderr)
        return 2
    env = os.environ.copy()
    commands = (
        _write_command(worktree), _write_command(common_dir),
        'probe_pid=$(ps -p $$ -o pid=) || exit 1\n[ -n "$probe_pid" ] || exit 1\n',
        _write_command(scratch),
    )
    results = {name: _attempt(name, template, command, env, worktree)
               for name, command in zip(PROBES, commands)}
    print("envelope: " + " ".join(f"{name}={results[name]}" for name in PROBES)
          + f" template={shlex.quote(template)}")
    if args.json:
        print(json.dumps({**results, "template": template, "worktree": str(worktree),
                          "common_dir": str(common_dir),
                          "checked_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
                         separators=(",", ":")))
    if args.render_brief:
        print(render_brief(results))
    return 2 if "error" in results.values() else 0


if __name__ == "__main__":
    raise SystemExit(main())
