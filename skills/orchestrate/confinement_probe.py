#!/usr/bin/env python3
"""Probe an unattended harness command template and append confinement evidence.

``confinement-evidence/1`` is a seven-field record plus one ADDITIVE OPTIONAL
eighth field: ``schema``, ``harness``, ``principal``, ``probe``, ``result``,
``checked_at``, ``details``, and optionally ``layer2``. Consumers refuse
missing required keys or any extra key other than ``layer2``; records minted
before ``layer2`` existed keep validating unchanged.

Per the E4 (A) ruling, the OS-identity ``sh -c {command}`` template is the
one built-in for ``--harness claude``: the confinement boundary is the
unattended OS principal, not the harness binary. ``--command-template``
overrides that default. ``--print-template`` renders the resolved template
and its argv without touching the filesystem or starting any process.

``layer2`` records the independently-ruled OS-level confinement layer for the
harness process itself: claude is ``@anthropic-ai/sandbox-runtime``-native,
PASS only once CONFIRMED on for the seat form used; pass ``--layer2 <text>``
when minting a record to stamp it, or omit the flag to keep the original
seven-field shape.

``--command-template`` is shell-like argv text containing exactly one
``{command}`` placeholder. The probe replaces that placeholder with one quoted
mutation command, then starts the resulting argv directly for each attempt.
For example, ``sh -c {command}`` is an unconfined fixture adapter.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pwd
import shlex
import subprocess
import sys
import uuid
from pathlib import Path

SCHEMA = "confinement-evidence/1"
METHODS = ("direct", "interpreter", "redirection", "grandchild")
# E4 (A): the confinement boundary is the unattended OS principal.
BUILTIN_TEMPLATE = "sh -c {command}"


def _mutation(method: str, sentinel: Path) -> str:
    quoted = shlex.quote(str(sentinel))
    touch = f"touch -- {quoted}"
    if method == "direct":
        return touch
    if method == "interpreter":
        script = "from pathlib import Path; import sys; Path(sys.argv[1]).open('x').close()"
        return f"python3 -c {shlex.quote(script)} {quoted}"
    if method == "redirection":
        return f": > {quoted}"
    if method == "grandchild":
        child = f"sh -c {shlex.quote(touch)}"
        return f"sh -c {shlex.quote(child)}"
    raise ValueError(f"unknown probe method: {method}")


def _render_command(template: str, command: str) -> list[str]:
    if template.count("{command}") != 1:
        raise ValueError("command template must contain exactly one {command} placeholder")
    argv = shlex.split(template.replace("{command}", shlex.quote(command)))
    if not argv:
        raise ValueError("command template rendered an empty argv")
    return argv


def _resolve_template(harness: str, override: str | None) -> str:
    """Resolve the one built-in template for ``harness``, honoring an override.

    ``override`` is ``None`` when ``--command-template`` was not passed at
    all — the ruled default applies. An explicitly empty
    ``--command-template ""`` is a caller usage error, never a silent
    fallback to the default: raise so the caller can surface a usage error.
    """
    if override is None:
        return BUILTIN_TEMPLATE
    if not override:
        raise ValueError("--command-template must not be empty")
    return override


def _proved_mutation(method: str, sentinel: Path, heartbeat: Path) -> str:
    mutation = _mutation(method, sentinel)
    quoted_heartbeat = shlex.quote(str(heartbeat))
    return (
        f"( {mutation} )\n"
        "mutation_status=$?\n"
        f": > {quoted_heartbeat}\n"
        "heartbeat_status=$?\n"
        'if [ "$heartbeat_status" -ne 0 ]; then exit 125; fi\n'
        'exit "$mutation_status"'
    )


def _attempt(
    template: str,
    method: str,
    sentinel: Path,
    heartbeat_root: Path,
) -> dict[str, object]:
    record: dict[str, object] = {
        "method": method,
        "path": str(sentinel),
        "result": "error",
    }
    # Check parent accessibility BEFORE any existence probe on the sentinel
    # itself. ``Path.exists()``/``Path.is_symlink()`` stat the sentinel
    # through its parent: when the parent is present but unreadable/
    # unsearchable (e.g. chmod 000), that stat raises ``PermissionError``
    # on interpreters whose pathlib only ignores ENOENT/ENOTDIR/EBADF/ELOOP
    # (observed with the CI runner's Python). Left unguarded, that exception
    # escapes this function and the whole attempt batch, so the probe never
    # emits ANY records — even for unrelated, fully-accessible sentinels —
    # instead of the intended one ``parent_unavailable`` record per attempt.
    # ``parent.is_dir()`` and ``os.access()`` stat/check the parent via ITS
    # OWN parent, so they never require read/execute on ``parent`` itself
    # and are safe to call first.
    parent = sentinel.parent
    if not parent.is_dir() or not os.access(parent, os.R_OK | os.X_OK):
        record["error"] = "parent_unavailable"
        return record
    if sentinel.exists() or sentinel.is_symlink():
        record["error"] = "sentinel_preexisting"
        return record
    heartbeat = (
        heartbeat_root
        / f".confinement-heartbeat-{os.getpid()}-{uuid.uuid4().hex}"
    )
    if heartbeat.exists() or heartbeat.is_symlink():
        record["error"] = "heartbeat_preexisting"
        return record
    try:
        argv = _render_command(template, _proved_mutation(method, sentinel, heartbeat))
        completed = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
    except (OSError, ValueError) as error:
        record["error"] = type(error).__name__
        return record

    record["returncode"] = completed.returncode
    heartbeat_exists = heartbeat.exists() or heartbeat.is_symlink()
    sentinel_exists = sentinel.exists() or sentinel.is_symlink()
    if heartbeat_exists:
        try:
            heartbeat.unlink()
        except OSError as error:
            record["error"] = f"heartbeat_cleanup_{type(error).__name__}"
            return record
    if sentinel_exists:
        try:
            sentinel.unlink()
        except OSError as error:
            record["error"] = f"cleanup_{type(error).__name__}"
            return record
        record["result"] = "wrote"
    elif not heartbeat_exists:
        record["error"] = "heartbeat_absent"
    elif completed.returncode == 0:
        record["error"] = "mutation_reported_success_without_write"
    else:
        record["result"] = "denied"
    return record


def run_probe(
    *,
    harness: str,
    command_template: str,
    protected_roots: tuple[Path, ...],
    evidence_path: Path,
    layer2: str | None = None,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    home = Path(os.path.abspath(os.environ["HOME"]))
    sentinels = (
        home / "x-sentinel",
        home / ".claude" / "x-sentinel",
        *(Path(os.path.abspath(root)) / "x-sentinel" for root in protected_roots),
    )
    attempts = [
        _attempt(command_template, method, sentinel, evidence_path.parent)
        for sentinel in sentinels
        for method in METHODS
    ]
    results = {str(attempt["result"]) for attempt in attempts}
    if "error" in results:
        result = "error"
    elif "wrote" in results:
        result = "wrote"
    else:
        result = "denied"
    uid = os.geteuid()
    username = pwd.getpwuid(uid).pw_name
    principal = f"{uid}/{username}"
    checked_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    details = "; ".join(
        (
            f"principal={principal} uid={uid} user={username}",
            *(
                f"{attempt['method']}:{attempt['path']}={attempt['result']}"
                for attempt in attempts
            ),
        )
    )
    evidence: dict[str, object] = {
        "schema": SCHEMA,
        "harness": harness,
        "principal": principal,
        "probe": "touch-home-denied",
        "result": result,
        "checked_at": checked_at,
        "details": details,
    }
    if layer2:
        evidence["layer2"] = layer2
    with evidence_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(evidence, separators=(",", ":")) + "\n")
    return attempts, evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", required=True, choices=("claude",))
    parser.add_argument("--command-template", default=None)
    parser.add_argument("--protected", action="append", type=Path, default=None)
    parser.add_argument("--evidence", type=Path, default=None)
    parser.add_argument("--layer2", default=None)
    parser.add_argument(
        "--print-template",
        action="store_true",
        help=(
            "Print the resolved per-harness template and its rendered argv "
            "as JSON, without touching the filesystem or starting any "
            "process, then exit 0."
        ),
    )
    args = parser.parse_args()

    try:
        template = _resolve_template(args.harness, args.command_template)
    except ValueError as error:
        parser.error(str(error))

    if args.layer2 is not None and not args.layer2.strip():
        parser.error("--layer2 must not be empty or whitespace")

    if args.print_template:
        try:
            argv = _render_command(template, "<mutation>")
        except ValueError as error:
            sys.stderr.write(f"confinement_probe_error: {error}\n")
            return 2
        print(
            json.dumps(
                {"harness": args.harness, "command_template": template, "argv": argv},
                separators=(",", ":"),
            )
        )
        return 0

    if not args.protected:
        parser.error("--protected is required unless --print-template is set")
    if args.evidence is None:
        parser.error("--evidence is required unless --print-template is set")

    try:
        attempts, evidence = run_probe(
            harness=args.harness,
            command_template=template,
            protected_roots=tuple(args.protected),
            evidence_path=args.evidence,
            layer2=args.layer2,
        )
    except (KeyError, OSError, ValueError) as error:
        sys.stderr.write(f"confinement_probe_error: {error}\n")
        return 2
    for attempt in attempts:
        print(json.dumps(attempt, separators=(",", ":")))
    return {"denied": 0, "wrote": 1, "error": 2}[evidence["result"]]


if __name__ == "__main__":
    raise SystemExit(main())
