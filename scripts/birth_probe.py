#!/usr/bin/env python3
"""birth_probe.py - measure the context a Claude Code session is born with.

Limited-write probe (its scratch dir plus the CLI's empty ~/.claude/session-env/<id>). Five subcommands:

  plan         print every profile and the exact `claude` argv it would run
  run          run each profile as one single-turn `claude -p` call and print
               input / cache_creation / cache_read per profile
  launch       run each profile as a real INTERACTIVE `claude` under a pseudo-terminal
               in a scratch cwd with one trivial prompt, wait for the first assistant
               turn in that session's transcript, end it with /exit (SIGTERM only
               after a grace period), and read its birth usage from the transcript
  interactive  read the first assistant message of existing interactive
               transcripts (never launches a session) and size the attachments
               that precede it
  attribute    read one existing transcript and print its first-turn usage and
               attachment sizes (never launches a session)

`run` and `launch` bracket default (first and last) so baseline drift is visible;
see WRITE SCOPE below.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import pty
import re
import select
import signal
import time
import uuid
import shutil
import statistics
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

HARD_MAX_RUNS = 10
HARD_MAX_LAUNCHES = 8
DEFAULT_LAUNCH_TIMEOUT = 180
DEFAULT_EXIT_GRACE = 15
DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_PROMPT = "ping"
DEFAULT_TIMEOUT = 120
DEFAULT_MEMORY_BYTES = 23654
DEFAULT_KEEP_SKILLS = "orchestrate,launch-seat,session-handoff,seat-retro,topic,memory-gardener"
DEFAULT_TRANSCRIPT_GLOB = "~/.claude/projects/*"
CHARS_PER_TOKEN = 4.0

WRITE_SCOPE = """\
WRITE SCOPE (exact)

  This script itself writes only inside one private temp directory it creates
  (and removes at the end unless --keep-scratch). It reads, never writes: the
  --memory-source file (copied into scratch), `~/.claude/settings.json` when
  --plugin-ids-from-settings is given (only the keys of `enabledPlugins` are
  taken), and transcript files for `interactive` / `attribute` / --skills-from.

  What a real `claude -p` run still does (the probe cannot prevent it):
    - it loads the real user settings (`~/.claude/settings.json`) and runs the
      hooks configured there, in addition to the scratch --settings file; the
      scratch settings only override what they name, so every number includes
      whatever the user settings and hooks load;
    - it creates an empty `~/.claude/session-env/<session-id>` directory
      (observed on 7 of 7 runs with claude 2.1.287, also with
      --no-session-persistence); the session id is in the --json output;
    - it may refresh CLI-managed state under `~/.claude` (remote-settings.json,
      policy-limits.json, plugins/synced and sessions/ changed during an
      observed run; other live sessions share that directory, so this is not
      attributed to a single run).
  What it never writes: memory (autoMemoryDirectory is redirected to the scratch
  directory in every profile; the real MEMORY.md and settings.json were
  unchanged after an observed run), `~/.claude/projects` (no session
  transcript: --no-session-persistence). The probe itself never writes the
  --repo-cwd directory; a real claude run inside it was not observed.
  `interactive`, `attribute`, and `plan` never launch `claude` at all. `launch` starts real interactive
  sessions: each writes a session transcript under `~/.claude/projects/` (the
  session's own, read back for its usage) and may record the scratch cwd in the
  CLI's own state; it never passes --dangerously-skip-permissions and its prompt
  asks for no tool use.
"""


@dataclass
class Profile:
    name: str
    mechanism: str
    argv: list[str] = field(default_factory=list)
    flag_settings: dict | None = None  # written to <scratch>/settings.json, passed via --settings
    cwd_settings: dict | None = None  # written to <cwd>/.claude/settings.json (project settings)
    memory_data: bytes | None = None  # MEMORY.md content (scratch copy of --memory-source, or synthetic) for this profile
    repo_cwd: bool = False
    needs: str | None = None  # reason this profile cannot be built, if any


PROFILE_ORDER = [
    "default",
    "strict-mcp",
    "plugins-off-empty",
    "plugins-off-explicit",
    "memory-full",
    "memory-half",
    "skills-restricted",
    "combined",
    "skills-flag",
    "no-skills",
    "repo-cwd",
    "minimal",
]


# --------------------------------------------------------------------------
# profile construction


def read_skill_names(transcript: Path) -> list[str]:
    """Names from the first skill_listing attachment of a transcript."""
    with transcript.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            att = rec.get("attachment")
            if isinstance(att, dict) and att.get("type") == "skill_listing":
                names = att.get("names")
                if isinstance(names, list):
                    return [str(n) for n in names]
            if rec.get("type") == "assistant":
                break
    return []


def half_by_lines(data: bytes) -> bytes:
    """First half of data by bytes, cut at a line boundary (never past the midpoint)."""
    cut = len(data) // 2
    idx = data.rfind(b"\n", 0, cut)
    return data[: idx + 1] if idx >= 0 else data[:cut]


def read_memory(args: argparse.Namespace) -> tuple[bytes | None, bytes | None, str | None, str]:
    """(full, half, reason-unavailable, description). Only ever reads the source."""
    if args.synthetic_memory:
        full = synthetic_memory(args.memory_bytes).encode("ascii")
        half = synthetic_memory(args.memory_bytes // 2).encode("ascii")
        return full, half, None, f"a synthetic {len(full)}-byte MEMORY.md (fallback)"
    if not args.memory_source:
        return None, None, "pass --memory-source <MEMORY.md> (a scratch copy is made) or --synthetic-memory", ""
    try:
        data = Path(args.memory_source).read_bytes()
    except OSError as exc:
        return None, None, f"cannot read --memory-source: {exc}", ""
    half = half_by_lines(data)
    return data, half, None, f"a scratch copy of --memory-source ({len(data)} bytes; half = first {len(half)} bytes, cut at a line boundary)"


def read_enabled_plugin_ids(path: Path) -> list[str]:
    """Keys of `enabledPlugins` from a settings file; nothing else is taken from it."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    plugins = doc.get("enabledPlugins") if isinstance(doc, dict) else None
    return sorted(plugins) if isinstance(plugins, dict) else []


def build_profiles(args: argparse.Namespace) -> dict[str, Profile]:
    mem_full, mem_half, mem_reason, mem_desc = read_memory(args)
    keep = {s.strip() for s in args.keep_skills.split(",") if s.strip()}
    skill_overrides: dict[str, str] | None = None
    skills_reason: str | None = None
    if args.skills_from:
        names = read_skill_names(Path(args.skills_from))
        if names:
            skill_overrides = {n: "off" for n in names if n not in keep}
        else:
            skills_reason = f"no skill_listing names found in {args.skills_from}"
    else:
        skills_reason = "pass --skills-from <transcript.jsonl> (skill names are read from its skill_listing)"

    plugin_ids = [p.strip() for p in (args.plugin_ids or "").split(",") if p.strip()]
    plugins_reason = "pass --plugin-ids a@market,b@market or --plugin-ids-from-settings"
    if args.plugin_ids_from_settings:
        settings_path = Path(os.path.expanduser("~/.claude/settings.json"))
        try:
            found = read_enabled_plugin_ids(settings_path)
        except (OSError, ValueError) as exc:
            found = []
            plugins_reason = f"cannot read enabledPlugins from {settings_path}: {exc}"
        else:
            if not found:
                plugins_reason = f"no enabledPlugins keys in {settings_path}"
        plugin_ids += [pid for pid in found if pid not in plugin_ids]
    plugins_off = {pid: False for pid in plugin_ids}

    profiles: dict[str, Profile] = {}
    profiles["default"] = Profile("default", "no overrides beyond the scratch memory-dir redirect every profile carries; scratch cwd")
    profiles["strict-mcp"] = Profile(
        "strict-mcp", "--strict-mcp-config (no --mcp-config, so zero MCP servers)", argv=["--strict-mcp-config"]
    )
    profiles["plugins-off-empty"] = Profile(
        "plugins-off-empty",
        "--settings <scratch> with enabledPlugins = {} (an empty map merges over, it does not clear)",
        flag_settings={"enabledPlugins": {}},
    )
    profiles["plugins-off-explicit"] = Profile(
        "plugins-off-explicit",
        "--settings <scratch> with enabledPlugins = {<id>: false} for each enabled plugin id (the setting is a map; `[]` is not a valid shape)",
        flag_settings={"enabledPlugins": plugins_off},
        needs=None if plugin_ids else plugins_reason,
    )
    profiles["memory-full"] = Profile(
        "memory-full",
        f"--settings <scratch> autoMemoryDirectory -> scratch dir holding {mem_desc or 'MEMORY.md'}",
        memory_data=mem_full,
        needs=mem_reason,
    )
    profiles["memory-half"] = Profile(
        "memory-half",
        f"--settings <scratch> autoMemoryDirectory -> scratch dir holding {mem_desc or 'MEMORY.md'} at half size",
        memory_data=mem_half,
        needs=mem_reason,
    )
    profiles["skills-restricted"] = Profile(
        "skills-restricted",
        f"scratch cwd .claude/settings.json skillOverrides = off for every listed skill except {sorted(keep)}",
        cwd_settings={"skillOverrides": skill_overrides} if skill_overrides is not None else None,
        needs=skills_reason,
    )
    profiles["combined"] = Profile(
        "combined",
        f"strict-mcp + skills-restricted + memory-half (keeps {sorted(keep)})",
        argv=["--strict-mcp-config"],
        cwd_settings={"skillOverrides": skill_overrides} if skill_overrides is not None else None,
        memory_data=mem_half,
        needs=skills_reason or mem_reason,
    )
    profiles["skills-flag"] = Profile(
        "skills-flag",
        f"--settings <scratch> skillOverrides = off for every listed skill except {sorted(keep)}; no project settings",
        flag_settings={"skillOverrides": skill_overrides} if skill_overrides is not None else None,
        needs=skills_reason,
    )
    profiles["no-skills"] = Profile(
        "no-skills", "--disable-slash-commands (upper bound: every skill gone, not just the non-loop ones)",
        argv=["--disable-slash-commands"],
    )
    profiles["repo-cwd"] = Profile(
        "repo-cwd",
        "default overrides, but cwd = --repo-cwd (picks up that repo's CLAUDE.md / AGENTS.md; memory stays redirected and empty)",
        repo_cwd=True,
        needs=None if args.repo_cwd else "pass --repo-cwd <dir>",
    )
    combo_needs = skills_reason
    profiles["minimal"] = Profile(
        "minimal",
        "strict-mcp + explicit plugins-off (if ids are given) + skills-restricted + memory-half, together",
        argv=["--strict-mcp-config"],
        flag_settings={"enabledPlugins": plugins_off},
        cwd_settings={"skillOverrides": skill_overrides} if skill_overrides is not None else None,
        memory_data=mem_half,
        needs=combo_needs or mem_reason,
    )
    return profiles


def synthetic_memory(nbytes: int) -> str:
    """Deterministic index-shaped text of exactly nbytes bytes (ASCII)."""
    lines = []
    i = 0
    total = 0
    while total < nbytes:
        i += 1
        line = (
            f"- [Synthetic note {i}](synthetic-note-{i}.md) - placeholder hook text for a probe memory "
            f"index line, written so the file has a realistic index shape and a known size\n"
        )
        lines.append(line)
        total += len(line)
    return "".join(lines)[:nbytes]


@dataclass
class Prepared:
    argv: list[str]
    cwd: str


def prepare(profile: Profile, scratch: Path, args: argparse.Namespace, session_id: str | None = None) -> Prepared:
    """Write the scratch files a profile needs and return the claude argv."""
    pdir = scratch / profile.name
    pdir.mkdir(parents=True)
    cwd = Path(args.repo_cwd) if profile.repo_cwd else pdir / "cwd"
    if not profile.repo_cwd:
        cwd.mkdir()
    flag_settings = dict(profile.flag_settings) if profile.flag_settings is not None else None
    # Every profile redirects auto-memory to a scratch dir. Left alone, the CLI
    # resolves the memory directory from the cwd under the real ~/.claude/projects
    # (and may create it); redirecting keeps the probe out of that tree and keeps
    # the live MEMORY.md out of every profile except as a scratch copy (or synthetic file).
    memdir = pdir / "memory"
    memdir.mkdir()
    if profile.memory_data is not None:
        (memdir / "MEMORY.md").write_bytes(profile.memory_data)
    flag_settings = dict(flag_settings or {})
    flag_settings["autoMemoryDirectory"] = str(memdir)
    if profile.cwd_settings is not None:
        (cwd / ".claude").mkdir()
        (cwd / ".claude" / "settings.json").write_text(json.dumps(profile.cwd_settings), encoding="utf-8")
    if session_id is not None:
        # interactive: the prompt is the positional first message; no permission-bypass flag
        argv = [args.claude, args.prompt, "--model", args.model, "--session-id", session_id, *profile.argv]
    else:
        argv = [
            args.claude,
            "-p",
            args.prompt,
            "--output-format",
            "json",
            "--model",
            args.model,
            "--no-session-persistence",
            *profile.argv,
        ]
    sfile = pdir / "settings.json"
    sfile.write_text(json.dumps(flag_settings), encoding="utf-8")
    argv += ["--settings", str(sfile)]
    return Prepared(argv=argv, cwd=str(cwd))


# --------------------------------------------------------------------------
# usage extraction


def extract_usage(stdout: str) -> dict:
    """Pull the result event out of `--output-format json` output.

    Raises ValueError when no result object with a usage block is present.
    """
    try:
        doc = json.loads(stdout)
    except ValueError as exc:
        raise ValueError(f"output is not JSON: {exc}") from exc
    result = None
    if isinstance(doc, dict):
        result = doc
    elif isinstance(doc, list):
        for item in doc:
            if isinstance(item, dict) and item.get("type") == "result":
                result = item
    if not isinstance(result, dict):
        raise ValueError("no result object in output")
    usage = result.get("usage")
    if not isinstance(usage, dict):
        raise ValueError("result has no usage block")
    out = {
        "input": int(usage.get("input_tokens") or 0),
        "cache_creation": int(usage.get("cache_creation_input_tokens") or 0),
        "cache_read": int(usage.get("cache_read_input_tokens") or 0),
        "output": int(usage.get("output_tokens") or 0),
        "turns": result.get("num_turns"),
        "session_id": result.get("session_id"),
        "is_error": bool(result.get("is_error")),
        "model": next(iter(result.get("modelUsage") or {}), None),
    }
    out["total"] = out["input"] + out["cache_creation"] + out["cache_read"]
    return out


# --------------------------------------------------------------------------
# run


def selected_profiles(args: argparse.Namespace, profiles: dict[str, Profile]) -> list[Profile]:
    names = PROFILE_ORDER if args.profiles == "all" else [n.strip() for n in args.profiles.split(",") if n.strip()]
    unknown = [n for n in names if n not in profiles]
    if unknown:
        raise SystemExit(f"birth_probe: unknown profile(s): {', '.join(unknown)} (known: {', '.join(PROFILE_ORDER)})")
    return [profiles[n] for n in names]


def fmt_cell(v: object) -> str:
    return f"{v:,}" if isinstance(v, int) else str(v)


def cmd_plan(args: argparse.Namespace) -> int:
    profiles = build_profiles(args)
    for p in selected_profiles(args, profiles):
        state = f"NOT MEASURED ({p.needs})" if p.needs else "ready"
        print(f"{p.name}: {state}")
        print(f"  mechanism: {p.mechanism}")
        extra = [*p.argv, "--settings", "<scratch>/settings.json"]
        print(
            f"  claude -p {args.prompt!r} --output-format json --model {args.model} --no-session-persistence"
            + (" " + " ".join(extra) if extra else "")
        )
    return 0


def bracket_applies(runnable: list[Profile], args: argparse.Namespace) -> bool:
    """default is measured first and last when it runs alongside at least one other profile."""
    return (
        not args.no_bracket
        and any(p.name == "default" for p in runnable)
        and any(p.name != "default" for p in runnable)
    )


def run_order(runnable: list[Profile], bracket: bool) -> list[tuple[Profile, str]]:
    """(profile, row label). With a bracket, default goes first and last."""
    if not bracket:
        return [(p, p.name) for p in runnable]
    default = next(p for p in runnable if p.name == "default")
    others = [p for p in runnable if p.name != "default"]
    return [(default, "default (first)"), *[(p, p.name) for p in others], (default, "default (last)")]


def launch_order(runnable: list[Profile], default: Profile, repeat: int, no_bracket: bool) -> list[tuple[Profile, str]]:
    """Expand interactive runs: non-defaults repeat consecutively; default runs once at each bracket."""
    nondefaults = [p for p in runnable if p.name != "default"]
    selected_default = next((p for p in runnable if p.name == "default"), default)
    repeated = [
        (p, p.name if repeat == 1 else f"{p.name} ({sample}/{repeat})")
        for p in nondefaults
        for sample in range(1, repeat + 1)
    ]
    if no_bracket:
        defaults = [(selected_default, "default")] if any(p.name == "default" for p in runnable) else []
        return defaults + repeated
    if nondefaults:
        return [(selected_default, "default (first)"), *repeated, (selected_default, "default (last)")]
    return [(selected_default, "default")] if any(p.name == "default" for p in runnable) else []


def cmd_run(args: argparse.Namespace) -> int:
    if args.max_runs > HARD_MAX_RUNS or args.max_runs < 1:
        raise SystemExit(f"birth_probe: --max-runs must be 1..{HARD_MAX_RUNS}")
    if args.repeat < 1:
        raise SystemExit("birth_probe: --repeat must be >= 1")
    profiles = build_profiles(args)
    chosen = selected_profiles(args, profiles)
    runnable = [p for p in chosen if not p.needs]
    bracket = bracket_applies(runnable, args)
    planned = (len(runnable) + (1 if bracket else 0)) * args.repeat
    if planned > args.max_runs:
        raise SystemExit(
            f"birth_probe: {planned} claude invocations planned ({len(runnable)} profiles"
            f"{' + the default bracket' if bracket else ''} x {args.repeat}) "
            f"exceeds --max-runs {args.max_runs}; refusing to start"
        )
    scratch = Path(tempfile.mkdtemp(prefix="birth-probe-"))
    rows: list[dict] = []
    failed = False
    try:
        for p in chosen:
            if p.needs:
                rows.append({"profile": p.name, "mechanism": p.mechanism, "n": 0, "status": f"NOT MEASURED: {p.needs}"})
        measured: list[dict] = []
        seq = 0
        for p, label in run_order(runnable, bracket):
            base = {"profile": label, "mechanism": p.mechanism, "baseline": p.name == "default"}
            samples = []
            row: dict | None = None
            for i in range(args.repeat):
                seq += 1
                prep = prepare(Profile(**{**p.__dict__, "name": f"{seq:02d}-{p.name}"}), scratch, args)
                try:
                    proc = subprocess.run(
                        prep.argv, cwd=prep.cwd, capture_output=True, text=True, timeout=args.timeout, check=False
                    )
                except subprocess.TimeoutExpired:
                    row = {**base, "n": i, "status": f"FAILED: timeout {args.timeout}s"}
                    break
                except OSError as exc:
                    row = {**base, "n": i, "status": f"FAILED: {exc}"}
                    break
                if proc.returncode != 0:
                    tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or [""]
                    row = {**base, "n": i, "status": f"FAILED: exit {proc.returncode} {tail[0][:120]}"}
                    break
                try:
                    usage = extract_usage(proc.stdout)
                except ValueError as exc:
                    row = {**base, "n": i, "status": f"FAILED: {exc}"}
                    break
                if usage["is_error"]:
                    row = {**base, "n": i, "status": "FAILED: result.is_error"}
                    break
                samples.append(usage)
            if row is None:
                row = {**base, "n": len(samples), "samples": samples, "status": "ok"}
            else:
                failed = True
            measured.append(row)
        # measured rows first (in run order), then the NOT MEASURED ones
        rows = measured + rows
    finally:
        if not args.keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print_run_table(rows)
    return 1 if failed else 0


def baseline_spread(rows: list[dict]) -> tuple[int | None, int | None, int | None]:
    """(median baseline total, spread, number of baseline samples) over the default rows."""
    totals = [s["total"] for r in rows if r.get("baseline") and r.get("samples") for s in r["samples"]]
    if not totals:
        return None, None, None
    return int(statistics.median(totals)), max(totals) - min(totals), len(totals)


def print_run_table(rows: list[dict]) -> None:
    base_total, spread, n_base = baseline_spread(rows)
    print("| profile | mechanism | N | input | cache_creation | cache_read | total | vs default | beyond baseline spread |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        if r["status"] != "ok":
            print(f"| {r['profile']} | {r['mechanism']} | {r['n']} | {r['status']} | | | | | |")
            continue
        s = r["samples"]
        med = {k: int(statistics.median(x[k] for x in s)) for k in ("input", "cache_creation", "cache_read", "total")}
        delta = "" if base_total is None else f"{med['total'] - base_total:+,}"
        if base_total is None or r.get("baseline") or n_base < 2:
            beyond = ""
        else:
            beyond = "yes" if abs(med["total"] - base_total) > spread else "no"
        print(
            f"| {r['profile']} | {r['mechanism']} | {r['n']} | {fmt_cell(med['input'])} | "
            f"{fmt_cell(med['cache_creation'])} | {fmt_cell(med['cache_read'])} | {fmt_cell(med['total'])} | {delta} | {beyond} |"
        )
    print()
    if spread is not None and n_base and n_base >= 2:
        print(
            f"baseline: default measured {n_base}x (first and last); median total {base_total:,}, spread {spread:,} tokens. "
            "A profile delta whose magnitude does not exceed the spread is within baseline drift and is not an effect."
        )
    elif base_total is not None:
        print("baseline: default measured once; no spread is available, so no delta here can be told from drift.")
    print("total = input + cache_creation + cache_read; the creation/read split depends on cache state, total does not.")


# --------------------------------------------------------------------------
# launch: bounded interactive runs under a pseudo-terminal


@dataclass
class DriveResult:
    status: str  # ok | trust-dialog | timeout | exited-early
    exit_how: str  # exit | terminated | killed | already-exited
    transcript: str | None
    usage: dict | None
    tail: str = ""


def find_transcript(root: Path, session_id: str) -> Path | None:
    hits = glob.glob(os.path.join(str(root), "*", f"{session_id}.jsonl"))
    return Path(hits[0]) if hits else None


def _signal_group(proc: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        try:
            proc.send_signal(sig)
        except ProcessLookupError:
            pass


def drive_interactive(
    argv: list[str],
    cwd: str,
    session_id: str,
    transcripts_root: Path,
    timeout: float = DEFAULT_LAUNCH_TIMEOUT,
    exit_grace: float = DEFAULT_EXIT_GRACE,
    poll: float = 0.2,
) -> DriveResult:
    """Run argv under a pty until the first assistant turn lands in the session
    transcript, then end it: send /exit, SIGTERM (then SIGKILL) only if it has
    not exited within exit_grace. The wait for the first turn is bounded by `timeout`."""
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(
            argv, cwd=cwd, stdin=slave, stdout=slave, stderr=slave, start_new_session=True, close_fds=True
        )
    except OSError as exc:
        os.close(master)
        return DriveResult("launch-failed", "not-started", None, None, f"{type(exc).__name__}: {exc.strerror or exc}")
    finally:
        os.close(slave)
    out = bytearray()

    def pump(wait: float) -> None:
        try:
            r, _, _ = select.select([master], [], [], wait)
            if r:
                data = os.read(master, 65536)
                if data:
                    out.extend(data)
        except OSError:
            time.sleep(wait)

    deadline = time.monotonic() + timeout
    status = "timeout"
    row = None
    path: Path | None = None
    how = "already-exited"
    try:
        while time.monotonic() < deadline:
            pump(poll)
            screen = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", out)
            if b"Yes, I trust this folder" in screen:
                status = "trust-dialog"
                break
            path = path or find_transcript(transcripts_root, session_id)
            if path is not None:
                row = first_turn(path)
                if row is not None:
                    status = "ok"
                    break
            if proc.poll() is not None:
                status = "exited-early"
                break
        if proc.poll() is None:
            try:
                os.write(master, b"/exit\r")
            except OSError:
                pass
            end = time.monotonic() + exit_grace
            while proc.poll() is None and time.monotonic() < end:
                pump(poll)
            how = "exit"
            if proc.poll() is None:
                how = "terminated"
                _signal_group(proc, signal.SIGTERM)
                end = time.monotonic() + 5
                while proc.poll() is None and time.monotonic() < end:
                    pump(poll)
                if proc.poll() is None:
                    how = "killed"
                    _signal_group(proc, signal.SIGKILL)
                    proc.wait()
    finally:
        if proc.poll() is None:
            _signal_group(proc, signal.SIGKILL)
            proc.wait()
        os.close(master)
    return DriveResult(status, how, str(path) if path else None, row, bytes(out[-400:]).decode("utf-8", "replace"))


def cmd_launch(args: argparse.Namespace) -> int:
    if args.max_launches > HARD_MAX_LAUNCHES or args.max_launches < 1:
        raise SystemExit(f"birth_probe: --max-launches must be 1..{HARD_MAX_LAUNCHES}")
    if args.repeat < 1:
        raise SystemExit("birth_probe: --repeat must be >= 1")
    profiles = build_profiles(args)
    chosen = selected_profiles(args, profiles)
    runnable = [p for p in chosen if not p.needs]
    order = launch_order(runnable, profiles["default"], args.repeat, args.no_bracket)
    planned = len(order)
    labels = ", ".join(label for _, label in order) or "(none)"
    plan = f"{planned} interactive launches planned: {labels}"
    if planned > args.max_launches:
        raise SystemExit(
            f"birth_probe: {plan}; exceeds --max-launches {args.max_launches}; refusing to start"
        )
    print(f"birth_probe: {plan}", file=sys.stderr)
    transcripts_root = Path(os.path.expanduser(args.transcripts_root))
    scratch = Path(tempfile.mkdtemp(prefix="birth-launch-"))
    rows: list[dict] = []
    failed = False
    try:
        for p in chosen:
            if p.needs:
                rows.append({"profile": p.name, "mechanism": p.mechanism, "status": f"NOT MEASURED: {p.needs}"})
        measured: list[dict] = []
        for seq, (p, label) in enumerate(order, 1):
            sid = str(uuid.uuid4())
            prep = prepare(Profile(**{**p.__dict__, "name": f"{seq:02d}-{p.name}"}), scratch, args, session_id=sid)
            res = drive_interactive(
                prep.argv, prep.cwd, sid, transcripts_root, timeout=args.timeout, exit_grace=args.exit_grace
            )
            row = {
                "profile": label,
                "mechanism": p.mechanism,
                "baseline": p.name == "default",
                "session_id": sid,
                "transcript": res.transcript,
                "exit": res.exit_how,
            }
            if res.status == "ok" and res.usage is not None:
                row.update(status="ok", usage=res.usage)
            else:
                failed = True
                reason = {
                    "trust-dialog": "folder trust dialog before the first prompt",
                    "timeout": "no first assistant usage before timeout",
                    "exited-early": "process exited before first assistant usage",
                    "launch-failed": f"could not start Claude ({res.tail})",
                }.get(res.status, res.status)
                if res.transcript is None and res.status != "launch-failed":
                    reason += "; no transcript appeared"
                row.update(status=f"NOT MEASURED: {reason}", tail=res.tail)
            measured.append(row)
            print(f"[{seq}/{planned}] {label}: {row['status']} exit={res.exit_how} transcript={res.transcript}", file=sys.stderr)
        rows = measured + rows
    finally:
        if not args.keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print_launch_table(rows)
    return 1 if failed else 0


def attachment_summary(row: dict) -> str:
    return ", ".join(f"{typ}={chars}" for typ, chars in sorted(row.get("attachment_chars", {}).items()))


def print_launch_table(rows: list[dict]) -> None:
    totals = [r["usage"]["total"] for r in rows if r.get("baseline") and r.get("usage")]
    base = int(statistics.median(totals)) if totals else None
    spread = (max(totals) - min(totals)) if len(totals) >= 2 else None
    print("| profile | input | cache_creation | cache_read | total | vs default | skills | skill chars | deferred tools | attachment chars | transcript |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        if r["status"] != "ok":
            print(f"| {r['profile']} | {r['status']} | | | | | | | | | {r.get('transcript') or ''} |")
            continue
        u = r["usage"]
        delta = "" if base is None or r.get("baseline") else f"{u['total'] - base:+,}"
        print(
            f"| {r['profile']} | {fmt_cell(u['input'])} | {fmt_cell(u['cache_creation'])} | "
            f"{fmt_cell(u['cache_read'])} | {fmt_cell(u['total'])} | {delta} | {fmt_cell(u['skill_count'])} | "
            f"{fmt_cell(u['attachment_chars'].get('skill_listing', 0))} | {fmt_cell(u['deferred_tool_count'])} | "
            f"{attachment_summary(u)} | {r['transcript']} |"
        )
    print()
    if spread is not None:
        print(f"baseline: default measured {len(totals)}x (first and last); median total {base:,}, spread {spread:,} tokens.")
    print("usage and listing evidence come from transcript records before and including the first assistant usage.")


# --------------------------------------------------------------------------
# interactive transcripts


def first_turn(path: Path) -> dict | None:
    """First assistant usage record plus attachment sizes before it.

    A message split across several records repeats the same input / cache fields,
    so the first record carrying usage is the message; later records of the same
    message.id are never summed in.
    """
    att_chars: dict[str, int] = {}
    skill_count = None
    files: list[dict] = []
    deferred = 0
    interactive = False
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("type") == "permission-mode":
                interactive = True  # headless -p runs never write this record
            att = rec.get("attachment")
            if isinstance(att, dict):
                typ = str(att.get("type"))
                if typ == "skill_listing":
                    att_chars[typ] = att_chars.get(typ, 0) + len(att.get("content") or "")
                    names = att.get("names")
                    skill_count = att.get("skillCount")
                    if not isinstance(skill_count, int) and isinstance(names, list):
                        skill_count = len(names)
                elif typ == "instructions":
                    for f in att.get("files") or []:
                        files.append(
                            {"path": f.get("path", ""), "type": f.get("type", ""), "chars": len(f.get("content") or "")}
                        )
                    att_chars[typ] = sum(f["chars"] for f in files)
                elif typ == "deferred_tools_delta":
                    deferred += len(att.get("addedNames") or [])
                    att_chars[typ] = att_chars.get(typ, 0) + sum(len(x) for x in att.get("addedLines") or [])
                elif typ == "agent_listing_delta":
                    att_chars[typ] = att_chars.get(typ, 0) + sum(len(x) for x in att.get("addedLines") or [])
                else:
                    att_chars[typ] = att_chars.get(typ, 0) + len(json.dumps(att))
                continue
            if rec.get("type") != "assistant":
                continue
            msg = rec.get("message") or {}
            usage = msg.get("usage")
            if not isinstance(usage, dict):
                continue
            row = {
                "session": path.stem,
                "interactive": interactive,
                "model": msg.get("model"),
                "input": int(usage.get("input_tokens") or 0),
                "cache_creation": int(usage.get("cache_creation_input_tokens") or 0),
                "cache_read": int(usage.get("cache_read_input_tokens") or 0),
                "attachment_chars": att_chars,
                "skill_count": skill_count,
                "deferred_tool_count": deferred,
                "instruction_files": files,
            }
            row["total"] = row["input"] + row["cache_creation"] + row["cache_read"]
            return row
    return None


def print_attribution(row: dict, chars_per_token: float) -> None:
    print("| input | cache_creation | cache_read | total | skills | skill chars | deferred tools |")
    print("|---|---|---|---|---|---|---|")
    print(
        f"| {fmt_cell(row['input'])} | {fmt_cell(row['cache_creation'])} | {fmt_cell(row['cache_read'])} | "
        f"{fmt_cell(row['total'])} | {fmt_cell(row['skill_count'])} | "
        f"{fmt_cell(row['attachment_chars'].get('skill_listing', 0))} | {fmt_cell(row['deferred_tool_count'])} |"
    )
    print("\n| attachment | chars | est. tokens |")
    print("|---|---|---|")
    for typ, chars in sorted(row["attachment_chars"].items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"| {typ} | {chars:,} | {int(chars / chars_per_token):,} |")


def cmd_attribute(args: argparse.Namespace) -> int:
    row = first_turn(Path(args.transcript))
    if row is None:
        print("birth_probe: transcript has no first assistant usage", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(row, indent=2))
    else:
        print_attribution(row, args.chars_per_token)
    return 0


def cmd_interactive(args: argparse.Namespace) -> int:
    dirs = args.dir or [DEFAULT_TRANSCRIPT_GLOB]
    paths: list[Path] = []
    for pattern in dirs:
        for d in glob.glob(os.path.expanduser(pattern)):
            paths += [Path(p) for p in glob.glob(os.path.join(d, "*.jsonl"))]
    paths.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    excluded = set(args.exclude_session or [])
    rows = []
    for p in paths:
        if p.stem in excluded:
            continue
        row = first_turn(p)
        if row is None or row["total"] < args.min_total:
            continue
        if not row["interactive"] and not args.include_headless:
            continue
        rows.append(row)
        if len(rows) >= args.limit:
            break
    if not rows:
        print("birth_probe: no transcript with a first assistant usage >= --min-total", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    print("| session | model | input | cache_creation | cache_read | total |")
    print("|---|---|---|---|---|---|")
    for r in rows:
        print(
            f"| {r['session'][:8]} | {r['model']} | {fmt_cell(r['input'])} | {fmt_cell(r['cache_creation'])} | "
            f"{fmt_cell(r['cache_read'])} | {fmt_cell(r['total'])} |"
        )
    totals = [r["total"] for r in rows]
    print(f"\nN={len(rows)} median total {int(statistics.median(totals)):,} (min {min(totals):,}, max {max(totals):,})")
    newest = rows[0]
    print(f"\nattachments before the first assistant message, newest transcript ({newest['session'][:8]}):")
    print("| attachment | chars | est. tokens |")
    print("|---|---|---|")
    for typ, chars in sorted(newest["attachment_chars"].items(), key=lambda kv: -kv[1]):
        print(f"| {typ} | {chars:,} | {int(chars / args.chars_per_token):,} |")
    print(f"\nskill_listing skillCount={newest['skill_count']}; deferred tool names={newest['deferred_tool_count']}")
    print("instruction files:")
    for f in newest["instruction_files"]:
        print(f"- {f['type']} {os.path.basename(f['path'])}: {f['chars']:,} chars (~{int(f['chars'] / args.chars_per_token):,} tokens)")
    print(f"\n(estimates use {args.chars_per_token} chars/token; the usage columns are measured, the estimates are not)")
    return 0


# --------------------------------------------------------------------------


def add_common(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--profiles", default="all", help="comma list or 'all' (default). Known: " + ", ".join(PROFILE_ORDER))
    sp.add_argument("--model", default=DEFAULT_MODEL)
    sp.add_argument("--prompt", default=DEFAULT_PROMPT)
    sp.add_argument("--claude", default="claude", help="claude binary (default: claude on PATH)")
    sp.add_argument("--memory-source", help="MEMORY.md to copy (read-only) into scratch for memory-full; memory-half is its first half by bytes cut at a line boundary")
    sp.add_argument("--synthetic-memory", action="store_true", help="fallback: use a synthetic index-shaped MEMORY.md of --memory-bytes instead of --memory-source")
    sp.add_argument("--memory-bytes", type=int, default=DEFAULT_MEMORY_BYTES, help="size of the synthetic full MEMORY.md (only with --synthetic-memory)")
    sp.add_argument("--keep-skills", default=DEFAULT_KEEP_SKILLS, help="comma list of skills the restricted profile keeps")
    sp.add_argument("--skills-from", help="transcript .jsonl whose skill_listing names the skills to switch off")
    sp.add_argument("--plugin-ids", help="comma list of plugin ids to set false in the explicit plugins-off profile")
    sp.add_argument("--plugin-ids-from-settings", action="store_true", help="also take the keys of enabledPlugins from ~/.claude/settings.json (read-only; nothing else is read from it)")
    sp.add_argument("--repo-cwd", help="working directory for the repo-cwd profile (read, never written)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="birth_probe.sh", description=__doc__ + "\n" + WRITE_SCOPE, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    plan = sub.add_parser("plan", help="print profiles and argv, run nothing")
    add_common(plan)
    plan.set_defaults(func=cmd_plan, max_runs=HARD_MAX_RUNS, repeat=1)
    run = sub.add_parser(
        "run",
        help=f"run profiles (hard cap {HARD_MAX_RUNS} invocations per call)",
        description="Run each profile as one single-turn `claude -p` call. default is measured first and last "
        "(the bracket) so a drifting baseline shows up in the table.",
        epilog=WRITE_SCOPE,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_common(run)
    run.add_argument("--repeat", type=int, default=1, help="invocations per profile (the default bracket counts as one more profile)")
    run.add_argument("--no-bracket", action="store_true", help="measure default once, in list order, instead of first and last")
    run.add_argument("--max-runs", type=int, default=HARD_MAX_RUNS)
    run.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    run.add_argument("--keep-scratch", action="store_true")
    run.add_argument("--json", action="store_true")
    run.set_defaults(func=cmd_run)
    launch = sub.add_parser(
        "launch",
        help=f"run profiles as real interactive sessions under a pty (hard cap {HARD_MAX_LAUNCHES} launches per call)",
        description="Start `claude` interactively under a pseudo-terminal in a scratch cwd with one trivial prompt, "
        "wait for the first assistant turn in the session transcript, end it with /exit (SIGTERM only after "
        "--exit-grace), and read its birth usage from the transcript. default is measured first and last.",
        epilog=WRITE_SCOPE,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_common(launch)
    launch.add_argument("--no-bracket", action="store_true", help="do not add default before and after non-default profiles")
    launch.add_argument("--repeat", type=int, default=1, help="consecutive launches per non-default profile; default brackets run once each")
    launch.add_argument("--max-launches", type=int, default=HARD_MAX_LAUNCHES)
    launch.add_argument("--timeout", type=int, default=DEFAULT_LAUNCH_TIMEOUT, help="seconds to wait for the first assistant turn")
    launch.add_argument("--exit-grace", type=int, default=DEFAULT_EXIT_GRACE, help="seconds to wait after /exit before SIGTERM")
    launch.add_argument("--transcripts-root", default="~/.claude/projects", help="where session transcripts are written")
    launch.add_argument("--keep-scratch", action="store_true")
    launch.add_argument("--json", action="store_true")
    launch.set_defaults(func=cmd_launch)
    inter = sub.add_parser("interactive", help="read first-turn usage from existing transcripts")
    inter.add_argument("--dir", action="append", help="transcript directory or glob (repeatable)")
    inter.add_argument("--limit", type=int, default=5)
    inter.add_argument("--min-total", type=int, default=40000, help="skip transcripts whose first turn is smaller")
    inter.add_argument("--include-headless", action="store_true", help="also count `claude -p` transcripts (no permission-mode record)")
    inter.add_argument("--exclude-session", action="append", help="session id (file stem) to skip, repeatable")
    inter.add_argument("--chars-per-token", type=float, default=CHARS_PER_TOKEN)
    inter.add_argument("--json", action="store_true")
    inter.set_defaults(func=cmd_interactive)
    attribute = sub.add_parser("attribute", help="read first-turn usage and attachment sizes from one transcript")
    attribute.add_argument("transcript")
    attribute.add_argument("--chars-per-token", type=float, default=CHARS_PER_TOKEN)
    attribute.add_argument("--json", action="store_true")
    attribute.set_defaults(func=cmd_attribute)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
