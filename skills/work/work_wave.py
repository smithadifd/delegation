#!/usr/bin/env python3
"""Mini-wave: run several independent ledger items at once.

``work_wave.py run <a> <b> ...`` reads the ready set once (``ledger ready``),
starts every named item that is in it as its own ``work_loop.py run <item>``
process on a bounded pool, and prints one combined summary. It is exactly
what ``work <item>`` does, once per item, side by side.

- Ready set: one ``ledger ready`` read before any item starts. A named item
  that is not in it is never started. Its card (``work_loop.py next``, a
  read) gives the reported step and, for a blocked item, the blocker ids.
- Single pass: an item that becomes ready while the run is going (its blocker
  closed) is not started in this run. Name it again in the next run.
- Isolation: each item is its own process with its own item id on the
  command line. Nothing mutable is shared between items. A failure, hold or
  refusal on one item does not stop or change the others.
- Card refresh: the single-item close already refreshes the card once. This
  file adds no refresh of its own.
- Claim lease: each item's process takes its claim as a lease and renews it
  from a heartbeat while a step runs. The wave adds no renewal of its own: a
  started item keeps its claim only while its own process is alive.
- Summary: output only, one line per item in the order named:
  ``<item>\t<final>\t<pr or ->\t<reason>``. It appends no event.

Final steps: ``done``, ``held``, ``blocked``, ``refused``, ``failed`` (the
item's process exited non-zero or printed no envelope), or the step the item
paused at for the session (``build``, ``review``, ``merge``, ``decide``)
when no ``WORK_RUNNER`` is set.

Public surface of the single-item helper this relies on: the ``run`` and
``next`` subcommands of ``work_loop.py`` and their JSON envelope
(``data.stopped_at``/``data.step``, ``data.reason``, ``data.card``). Nothing
is imported from it.

Environment:
    WORK_WAVE_JOBS   pool size (default 3; ``--jobs`` wins)
    WORK_LOOP        single-item helper to run (default: work_loop.py beside
                     this file); a test seam
    plus everything ``work_loop.py`` reads (LEDGER_*, WORK_RUNNER, ...), which
    each item's process inherits unchanged.

Exit codes: 0 the wave ran (per-item failures are in the summary); 2 usage;
3 refused (the ready set could not be read).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LEDGER = ROOT / "scripts" / "ledger"
DEFAULT_LOOP = HERE / "work_loop.py"

DEFAULT_JOBS = 3
READY_LIMIT = 100_000
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_REFUSED = 3

FINAL = {"done": "done", "hold": "held", "blocked": "blocked", "refused": "refused"}


class WaveError(Exception):
    """A refusal with a one-line message; never a stack trace."""


def loop_cmd() -> list[str]:
    helper = os.environ.get("WORK_LOOP") or str(DEFAULT_LOOP)
    return [sys.executable, helper]


def ready_set(db: str | None) -> set[str]:
    cmd = [sys.executable, str(LEDGER), "--json"]
    if db:
        cmd += ["--db", db]
    proc = subprocess.run(
        cmd + ["ready", "--limit", str(READY_LIMIT)], capture_output=True, text=True, check=False
    )
    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise WaveError(f"ledger ready failed: {proc.stderr.strip() or proc.stdout.strip()}")
    if not envelope.get("ok"):
        error = envelope.get("error") or {}
        if error.get("code") == "empty":
            return set()
        raise WaveError(f"ledger ready refused: {error.get('message', 'unknown error')}")
    data = envelope["data"]
    if data.get("truncated"):
        raise WaveError("ledger ready truncated its output; the ready set is incomplete")
    return {row["item_id"] for row in data["items"]}


def call_loop(args: list[str], db: str | None) -> tuple[int, dict[str, Any] | None, str]:
    cmd = loop_cmd()
    if db:
        cmd += ["--db", db]
    proc = subprocess.run(cmd + args, capture_output=True, text=True, check=False)
    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError:
        envelope = None
    if type(envelope) is not dict:
        envelope = None
    return proc.returncode, envelope, proc.stderr.strip()


def last_pr(card: dict[str, Any] | None) -> str | None:
    if not card:
        return None
    links = [row["target"] for row in card.get("links", []) if row.get("rel") == "pr"]
    return links[-1] if links else None


def outcome(item: str, code: int, envelope: dict[str, Any] | None, stderr: str, key: str) -> dict[str, Any]:
    """One summary row from a single-item envelope; ``key`` is stopped_at or step."""
    if code != 0 or envelope is None or not envelope.get("ok"):
        if envelope and envelope.get("error"):
            reason = str(envelope["error"])
        else:
            reason = stderr.splitlines()[-1] if stderr else f"exited {code} with no envelope"
        return {"item": item, "final": "failed", "pr": None, "reason": reason, "blockers": []}
    data = envelope.get("data") or {}
    step = str(data.get(key) or "")
    card = data.get("card") or {}
    if data.get("item") not in (None, item) or card.get("item_id") not in (None, item):
        return {
            "item": item,
            "final": "failed",
            "pr": None,
            "reason": f"envelope names {data.get('item') or card.get('item_id')}, not {item}",
            "blockers": [],
        }
    return {
        "item": item,
        "final": FINAL.get(step, step or "failed"),
        "pr": last_pr(card),
        "reason": str(data.get("reason") or ""),
        "blockers": list(card.get("blockers") or []),
        "steps": list(data.get("steps") or []),
    }


def card_path(card_dir: str, item: str) -> Path:
    separators = tuple(separator for separator in (os.sep, os.altsep) if separator)
    if (
        Path(item).is_absolute()
        or item in (".", "..")
        or any(separator in item for separator in separators)
    ):
        raise WaveError(f"unsafe item id for --card-dir: {item!r}")
    directory = Path(card_dir).resolve()
    path = (directory / f"{item}.card.md").resolve()
    try:
        path.relative_to(directory)
    except ValueError:
        raise WaveError(f"card path for {item!r} resolves outside --card-dir")
    return path


def run_item(item: str, db: str | None, scopes: tuple[str, ...], card_dir: str | None) -> dict[str, Any]:
    args = ["run", item]
    for scope in scopes:
        args += ["--merge-scope", scope]
    if card_dir:
        try:
            path = card_path(card_dir, item)
        except WaveError as exc:
            return {
                "item": item,
                "final": "refused",
                "pr": None,
                "reason": str(exc),
                "blockers": [],
                "started": False,
            }
        args += ["--card-md", str(path)]
    try:
        code, envelope, stderr = call_loop(args, db)
    except OSError as exc:
        return {"item": item, "final": "failed", "pr": None, "reason": str(exc), "blockers": []}
    row = outcome(item, code, envelope, stderr, "stopped_at")
    row["started"] = True
    return row


def report_unstarted(item: str, db: str | None) -> dict[str, Any]:
    """An item outside the ready set: read its card, start nothing."""
    try:
        code, envelope, stderr = call_loop(["next", item], db)
    except OSError as exc:
        return {"item": item, "final": "failed", "pr": None, "reason": str(exc), "blockers": [], "started": False}
    row = outcome(item, code, envelope, stderr, "step")
    if row["final"] not in ("failed", "done"):
        if row["blockers"] or row["final"] == "blocked":
            row["final"] = "blocked"
            row["reason"] = "not in ledger ready; blocked by " + (", ".join(row["blockers"]) or "(status blocked)")
        else:
            row["reason"] = f"not in ledger ready; resume with work {item}: {row['reason']}"
    row["started"] = False
    return row


def summary_line(row: dict[str, Any]) -> str:
    return "\t".join([row["item"], row["final"], row.get("pr") or "-", row.get("reason") or ""])


def resolve_jobs(value: int | None) -> int:
    if value is None:
        raw = os.environ.get("WORK_WAVE_JOBS", "")
        try:
            value = int(raw) if raw else DEFAULT_JOBS
        except ValueError:
            raise WaveError(f"WORK_WAVE_JOBS must be an integer, got {raw!r}")
    if value < 1:
        raise WaveError("jobs must be >= 1")
    return value


def wave(
    items: list[str],
    db: str | None,
    *,
    jobs: int,
    scopes: tuple[str, ...] = (),
    card_dir: str | None = None,
) -> dict[str, Any]:
    ordered = list(dict.fromkeys(items))
    ready = ready_set(db)
    to_start = [item for item in ordered if item in ready]
    rows: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {item: pool.submit(run_item, item, db, scopes, card_dir) for item in to_start}
        for item in ordered:
            if item not in ready:
                rows[item] = report_unstarted(item, db)
        for item, future in futures.items():
            try:
                rows[item] = future.result()
            except Exception as exc:  # isolation: one item's error stays on its row
                rows[item] = {"item": item, "final": "failed", "pr": None, "reason": str(exc), "blockers": [], "started": True}
    results = [rows[item] for item in ordered]
    return {
        "items": results,
        "summary": [summary_line(row) for row in results],
        "jobs": jobs,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="work_wave", description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="ledger database (default: LEDGER_DB)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run", help="run several independent items at once")
    p_run.add_argument("items", nargs="+")
    p_run.add_argument("--jobs", type=int, help=f"pool size (default WORK_WAVE_JOBS or {DEFAULT_JOBS})")
    p_run.add_argument("--merge-scope", action="append", default=[])
    p_run.add_argument("--card-dir", help="write each closed item's refreshed card to <dir>/<item>.card.md")
    p_run.add_argument("--summary", help="also write the summary lines to this file")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_OK if exc.code == 0 else EXIT_USAGE
    db = args.db or os.environ.get("LEDGER_DB") or None
    try:
        jobs = resolve_jobs(args.jobs)
    except WaveError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, sort_keys=True))
        return EXIT_USAGE
    try:
        out = wave(args.items, db, jobs=jobs, scopes=tuple(args.merge_scope), card_dir=args.card_dir)
    except WaveError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, sort_keys=True))
        return EXIT_REFUSED
    print(json.dumps({"ok": True, "data": out}, sort_keys=True), flush=True)
    if args.summary:
        try:
            Path(args.summary).write_text("".join(line + "\n" for line in out["summary"]))
        except OSError as exc:
            print(f"work_wave: summary write failed: {exc}", file=sys.stderr)
            return EXIT_REFUSED
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
