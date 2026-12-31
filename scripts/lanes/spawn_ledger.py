#!/usr/bin/env python3
"""Spawn ledger — the mechanical context rail for OMP and Claude seats.

Normative source: `<roadmaps>/wave-current.md` § Queue CO row CO3 —
"The spawn-ledger helper reads the seat's own context size and turn count from
the OMP session JSONL at every launch and writes it to the ledger; when the peak
crosses the model-aware STOP limit it emits a `STOP-AND-HAND-OFF` line, and
`close_records_rail.py` refuses to certify a close whose ledger shows a crossing
without that line."

The prose rail ("hand off before 200k") was breached silently at #318, #324 and
#326 — a sentence a seat can skip. This helper makes the reading mechanical:

    python3 spawn_ledger.py --scratch <watch-dir> [--harness {omp,claude}]
                            [--seat-id <uuid>] [--label <text>]
                            [--session <session.jsonl>] [--allow-path]
                            [--model <pinned id>]
                            [--reconcile-transcript <session.jsonl>
                             [--reconcile-only]]

`--model` is a pinned model id for the selected harness. Claude `[1m]` ids use
a 300000-token STOP. OMP ids resolve their window from `omp models --json`,
cap STOP at 300000, and can inject a frozen catalog with
`LAUNCH_SEAT_OMP_CATALOG`. `LAUNCH_SEAT_STOP_TOKENS` overrides the default.

run in the SAME bash call as every `grok -p` / `claude -p` / `codex exec` /
`omp -p` launch, alongside the atomic spawns.tsv append below. The seat id is
taken from `--seat-id`, or from field 2 of the launcher's
`<watch-dir>/watcher.ready` receipt; it is never inferred from cwd. It appends
ONE line per launch to `<watch-dir>/context.tsv`:

    <iso ts>\tlaunch\t<label>\tturns=<n>\tcontext=<n>\tpeak=<n>\tbound=<how>\tsession=<name>

and, the first time a label+session peak crosses a threshold (diet warning
or STOP), a second line of that kind — repeated polls at the same
threshold for that session do not reprint it:

    <iso ts>\tSTOP-AND-HAND-OFF\t<label>\tpeak=<n>\tlimit=<limit>\t<advice>

Both lines are printed to stdout as well, so the crossing is visible in the
seat's own transcript at the moment it happens. A crossing exits 3 — distinct
from 0 — so a seat that chains `spawn_ledger.py … && <launch>` stops instead of
launching another row on a context it should be handing off.

A third kind of row is the early alarm for a context that fills fast:

    <iso ts>\tGROWTH-WARN\t<label>\ttrigger=<rise|young>\tpeak=<n>\tsession=<name>\t<warning>

`rise` is a peak 100,000 or more above the lowest peak of an earlier row of the
same session from the last 3 minutes. `young` is a peak of 232,000 or more
within 15 minutes of the session's first row. Each trigger is written once per
session, for every work kind (a kind with no STOP threshold included) unless
`--no-directives` is given, and never changes the exit code.

`context.tsv` is deliberately NOT `spawns.tsv`. The shipped spawn-ledger rail
(`close_records_rail.check_spawn_ledger`) counts every non-empty line of
`spawns.tsv` as one launch and compares that count to the stamp's total, and
`session-handoff/SKILL.md` tells the close to total lines from that file by
hand; a rail marker line in there would be miscounted as a spawn by both.

**`--spawn-line <text>` (CV11 — the #358 CU1-sonnet-r1 / CU1-codex-r1
collision).** Two seats used to append their own `spawns.tsv` row by hand
(`printf '<ts>\t<label>\t<model>\tkind=...\t<artifact>\n' >> spawns.tsv` in
their own shell), and two concurrent launches could interleave their two
`printf` outputs into one garbled row. `--spawn-line` is the atomic
replacement: it appends `text` to `<scratch>/spawns.tsv` as ONE line, under an
exclusive `fcntl.flock` bracketing a SINGLE `os.write` call, so its bytes
cannot be torn apart by a concurrent caller's write to the same file. When
`--spawn-line` is given it is the ONLY action `main()` takes — no session is
read, no `context.tsv` line is written, `--session`/`--label`/`--allow-path`
are ignored — so a seat runs the helper twice in the same bash call, once for
each ledger:

    python3 spawn_ledger.py --scratch <watch-dir> --seat-id <uuid> --label <row>  # context.tsv
    python3 spawn_ledger.py --scratch <dir> --spawn-line "$(printf '...')"  # spawns.tsv

Every row `--spawn-line` writes ends with a `parent=<uuid>` field naming the
calling seat's own session, unless the text already carries one. An embedded
`parent=` is refused when repeated, when it is neither a UUID nor `unknown`, or
when it is a UUID that differs from the resolved parent. An embedded
`parent=unknown` is replaced when the caller resolves a UUID. The id comes from
`--parent-session`, else `CLAUDE_SESSION_ID`, else `CLAUDE_CODE_SESSION_ID`
(the variable Claude Code exports to its Bash tool calls), else `--session-id`;
an empty or malformed `--parent-session` is refused, a malformed environment
value is skipped for the next source, and when none holds a UUID the field
reads `parent=unknown` rather than being omitted. An embedded `parent=` is
accepted only as the last field or immediately before a final `child=`. A
non-final `child=` field is discarded. Older rows without these fields still
parse everywhere the file is read.

An embedded newline or carriage return in `text` is collapsed to a space —
one call can never forge more than the one row it is billed as — but internal
tabs are the caller's own tab-separated fields and are kept untouched. Exit is
always 0 on success (a spawn-line append carries no context-peak concept) or
`EXIT_REFUSED` on the same scratch-dir and appended-to-never-through refusals
`context.tsv` already carries. `append_ledger` (`context.tsv`) is hardened the
same way — a single `os.write` of its whole record under the same
`fcntl.flock`, via the shared `_atomic_append` — so a concurrent context-ledger
write cannot tear a launch/hand-off record apart either.

**`--reconcile-transcript <session.jsonl>` (agent-spawn accounting).** A
sub-agent started through the Agent tool (older transcripts call it `Task`)
leaves no launcher call, so nothing appends its `spawns.tsv` row and the
spawn count the wave budget compares against undercounts. The reconcile mode
reads the seat's own Claude transcript, dedupes assistant messages by
`message.id` (one message is repeated across several lines), finds every
`tool_use` block named `Agent`/`Task`, and appends a row for each call that has
none yet:

    <iso ts>\tagent:<subagent_type> <description>\t<model>\tkind=<kind>\tagent=<tool_use id>\tparent=<seat session uuid>[\tchild=<agent id>][\tmodel_source=call][\tnote=deferred-expired]

`parent` is the reconciled transcript's own session id (its file stem; `unknown`
when the stem is not a UUID). `child` is the sub-agent's agent id (Claude Code
sub-agent transcripts carry no session uuid of their own), added only when its
transcript (`<session>/subagents/agent-<id>.jsonl`, tied to the call by its
`.meta.json` `toolUseId`) exists and its first line carries that `agentId` and
the parent's `sessionId`.

`kind` is `agent-build` for `builder` and `agent-review(<subagent type>)` for
every other type, the type recorded verbatim in the parenthetical. `<model>`
prefers the served id from the child transcript. While a verified child
transcript has no assistant model and the parent has no completed tool result,
the call is deferred. A background launch acknowledgment is not completion;
that call is also deferred before its child transcript appears. A background
call left with neither a child transcript nor a completion result is deferred
rather than written from the bare launch — but not for ever: once
`DEFERRED_EXPIRY_SECONDS` (six hours) have passed since the call's timestamp,
the row is written anyway from the call's model input with `model_source=call`
(`unspecified` when the call carried none) and `note=deferred-expired`, so the
launch budget counts the launch instead of silently dropping it; a call whose
timestamp is missing or unparsable has no known age and stays deferred. A
deferred-expired row still upgrades in place when the call later resolves: a
rewrite replaces the alias model with the served id, adds the `child=`
attribution and drops both `model_source=call` and the note.
Once the parent records completion, a child that still has no
served id is written with the call's model input and `model_source=call`
(`unspecified` when the call carried none). A call already has a row when a
row carries `agent=<its tool_use id>`, or — for a hand-written row
without that field — when one unclaimed row has the same kind, a compatible
model (equal ids, or a bare family name against an id of that family; an empty
or placeholder model never matches) and a timestamp within
`RECONCILE_MATCH_SECONDS`; a missing or unparsable timestamp never matches.
Each hand row satisfies at most one call. Rerunning appends nothing. Sub-agent
(`isSidechain`) records are not the seat's own calls and are skipped. Malformed
transcript lines are counted and reported (`skipped_lines=N`); one that looks
like an Agent tool call is refused instead. The rows go out as one atomic
append. In the Claude budget check the reconcile runs automatically over the
seat's own resolved transcript, before anything is counted; an explicit
`--reconcile-transcript` naming a different file is refused. `--reconcile-only`
stops after the reconcile.

**The peak is the highest context the seat ever held, not its current one.** A
compaction pulls the current reading back down (session #324 compacted at
235,667 and carried on at ~44k); the crossing still happened, and the hand-off
is still owed.

With `--harness claude`, context is the LAST assistant record's
`input_tokens + cache_read_input_tokens + cache_creation_input_tokens` from
the seat's own `projects/<cwd-slug>/<session-id>.jsonl` in the home folder's
`.claude`. With a resolved seat id, a complete `CLAUDE_TRANSCRIPT_PATH`
override is accepted
only when its filename UUID matches that id; otherwise the UUID finds the one
matching transcript across the projects root. Legacy callers without a seat
id resolve `CLAUDE_TRANSCRIPT_PATH`, then `CLAUDE_SESSION_ID`, then
`--session-id`, then the unique newest-mtime JSONL under the cwd slug. Every
attempted source is logged. Selection safely opens and validates the regular
file once, and keeps that exact descriptor alive through context parsing; the
accepted pathname is never reopened after descriptor validation. A missing,
wrong, malformed, unreadable or corrupt input prints `UNAVAILABLE` and writes
no ledger record, so partial evidence can never emit a false STOP.

For the default OMP harness, context size comes from the assistant turn's
`contextSnapshot.promptTokens` —
OMP's own count of the prompt it sent. When that key is absent the reading falls
back to `usage.input + usage.cacheRead`, which is the same number: verified
against a live session (`input 45881 + cacheRead 21632 == promptTokens 67513`).
Turns are assistant messages: one model response, one turn.

An OMP `--seat-id <uuid>` resolves only timestamp-prefixed transcripts named
`agent/sessions/*/<timestamp>_<uuid>.jsonl` in the home folder's `.omp`, then
verifies that the transcript's leading `session.id` is the same UUID. A
malformed id, no match, duplicate matches, an unsafe path, or an identity
mismatch is a named refusal.
When `--seat-id` is omitted, field 2 of `<scratch>/watcher.ready` supplies the
same UUID. Claude resolution uses that UUID to find its one transcript across
the home folder's `.claude/projects/*/`, independent of the process cwd. An
explicit id wins over the receipt; neither harness falls back to cwd or mtime.

The older explicit OMP `--session` path remains for compatibility and fixtures.
When supplied with `--seat-id`, both inputs must name the same transcript.
Without `--allow-path`, the path-only mode retains its ownership and
containment checks; with `--allow-path`, it records `bound=unverified`.
Ordinary context checks use the seat-id path above and record `bound=match`.

The session path is resolved exactly ONCE, strictly, and containment-checked
against the home folder's `.omp/agent/sessions/` — the same guard, and the
same reasons, as `omp_error_ledger.py` (CM9's D1/D3; see that module's
docstring for why `strict=True` is load-bearing and why a `HOME`-derived
boundary is intentional rather than a security control). `--allow-path` is
the explicit escape for
fixtures and tests; it skips the containment check AND the identity check, so
it always records `bound=unverified`.

The ledger is appended TO, never THROUGH: a pre-existing `context.tsv` that is
a symlink (or any non-regular file) is refused, and the open carries
`O_NOFOLLOW`. `--scratch` still has no allowed root to be contained against (D7
— real scratch dirs live under `/private/tmp/…` and a test's under
`/var/folders/…`), but the filesystem root, HOME and a repository checkout are
refused as scratch dirs.

Stdlib only. Never reads or writes a live transcript's content — only counters.

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
import datetime as _datetime
import errno
import fcntl
import json
import os
import re
import stat as _stat
import tempfile
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, NoReturn

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
import lane_engine_identity

# The rail's threshold, in prompt tokens. A peak STRICTLY greater than this is a
# crossing; exactly 200,000 is not (the standard window's own size).
CONTEXT_LIMIT = 200_000
MODEL_WINDOW_TABLE = ROOT / "skills" / "_lib" / "model-windows.tsv"
SELF_CONTAINED_KINDS = frozenset({"CHART", "RETRO", "CLOSE", "DIRECTOR"})
SUPPORTED_KINDS = (
    "CHART",
    "ROLL",
    "RETRO",
    "CLOSE",
    "MERGE",
    "SWEEP",
    "DIRECTOR",
    "continuation",
)
DIET_WARN_LIMIT = 120_000
# Appended to a ROLL or continuation seat's STOP-AND-HAND-OFF message only:
# MERGE and SWEEP seats run from merge-sweep.md, which has its own Stop rules.
ROLL_WRAP_POINTER = (
    "; read skills/orchestrate/references/seat-cards/roll-wrap.md § Stop rules"
)

HANDOFF_TOKEN = "STOP-AND-HAND-OFF"
DIET_WARN_TOKEN = "DIET-WARN"
GROWTH_WARN_TOKEN = "GROWTH-WARN"
GROWTH_RISE_TOKENS = 100_000
GROWTH_RISE_WINDOW = _datetime.timedelta(minutes=3)
GROWTH_YOUNG_TOKENS = 232_000
GROWTH_YOUNG_WINDOW = _datetime.timedelta(minutes=15)
GROWTH_ADVICE = (
    "stop reading in your own thread; send the next look to a reader subagent; "
    "tell the director what filled you"
)
LEDGER_NAME = "context.tsv"
SPAWNS_LEDGER_NAME = "spawns.tsv"
PARENT_UNKNOWN = "unknown"

# How the measured session was tied to the caller. `self` — the helper found
# the caller's own transcript itself. `match` — the caller named a session and
# it IS the one the helper found. `unverified` — nothing could be checked; the
# close-records rail refuses a ledger carrying one of these.
BOUND_SELF = "self"
BOUND_MATCH = "match"
BOUND_UNVERIFIED = "unverified"

# Exit codes. 3 is the crossing: not an error, a STOP.
EXIT_OK = 0
EXIT_MISSING = 1
EXIT_REFUSED = 2
EXIT_CROSSED = 3

# Pinned model ids accepted by the watcher. Keep the Claude and OMP grammars
# separate: a provider/model selector must never acquire Claude semantics.
_PINNED_MODEL_RE = re.compile(r"^claude-[a-z0-9][a-z0-9.-]*(\[1m\])?$")
_OMP_MODEL_RE = re.compile(
    r"^[a-z0-9][a-z0-9-]*/[A-Za-z0-9][A-Za-z0-9._:-]*$"
)


def _refuse_omp_window(model: str, detail: str) -> NoReturn:
    print(
        f"spawn_ledger.py: secondary model {model!r} has no usable context window "
        f"({detail}; launch_seat_model_window_unknown)",
        file=sys.stderr,
    )
    raise SystemExit(EXIT_REFUSED)


def _secondary_surface() -> str:
    """Return the engine adapter's driving surface: the one accepted secondary
    harness value.

    Called only on a path that is not the Claude path: never at import, never
    for --help and never to build the argument parser. An unavailable or
    refused adapter raises; the caller refuses and records nothing.
    """
    return lane_engine_identity.engine_call("M", "surfaces", {})["driving_surface"]


def _resolve_omp_context_window(model: str, surface: str) -> int:
    catalog_path = os.environ.get("LAUNCH_SEAT_OMP_CATALOG")
    try:
        if catalog_path is not None:
            catalog = lane_engine_identity.engine_call(
                "M", "catalog_decode",
                {"surface": surface, "raw": Path(catalog_path).read_text(encoding="utf-8")},
            )
        else:
            catalog = lane_engine_identity.engine_call("M", "catalog", {"surface": surface})
    except (OSError, UnicodeError, ValueError) as exc:
        _refuse_omp_window(model, f"catalog unavailable: {exc}")
    for entry in catalog["models"]:
        if entry["selector"] == model:
            window = entry["context_window"]
            if type(window) is not int or window <= 0:
                _refuse_omp_window(model, "contextWindow is not a positive integer")
            return window
    _refuse_omp_window(model, "selector is absent from catalog")


class ContextRails(NamedTuple):
    wrap_tokens: int | None
    stop_tokens: int | None


def lookup_claude_table_window(model: str) -> int | None:
    """Return the model's window from the shared model table, or None if absent.

    Raises SystemExit when the id is not a pinned Claude id or the table is
    unreadable; a well-formed id the table does not list is not an error here.
    """
    if not _PINNED_MODEL_RE.match(model):
        print(
            f"spawn_ledger.py: --model {model!r} is not a pinned Claude "
            "model id (launch_seat_model_unpinned)",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_REFUSED)

    exact: dict[str, int] = {}
    suffixes: list[tuple[str, int]] = []
    try:
        rows = MODEL_WINDOW_TABLE.read_text(encoding="utf-8").splitlines()
        for line_number, raw in enumerate(rows, 1):
            if not raw or raw.startswith("#"):
                continue
            match, key, raw_window = raw.split("\t")
            window = int(raw_window)
            if window <= 0 or match not in {"model", "suffix"}:
                raise ValueError
            if match == "model":
                exact[key] = window
            else:
                suffixes.append((key, window))
    except (OSError, ValueError) as exc:
        print(
            f"spawn_ledger.py: invalid model window table at "
            f"{MODEL_WINDOW_TABLE}: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_REFUSED) from exc

    if model in exact:
        return exact[model]
    for suffix, window in suffixes:
        if model.endswith(suffix):
            return window
    return None


def resolve_claude_context_window(model: str | None) -> int:
    """Return the model's context window from the shared model table."""
    if model is None:
        return CONTEXT_LIMIT
    window = lookup_claude_table_window(model)
    return CONTEXT_LIMIT if window is None else window


def resolve_context_window(model: str | None, harness: str = "claude") -> int:
    """Return the validated model's actual context window.

    `claude` is the only literal harness value. Any other value is checked
    against the engine adapter's driving surface, read once per call. Order of
    refusals: a value the adapter does not report is
    `launch_seat_harness_invalid`; a model that is not a provider/model
    selector is `launch_seat_model_unpinned`; an adapter that cannot answer is
    `launch_seat_model_window_unknown`. No refusal falls back to the Claude
    window.
    """
    if harness == "claude":
        return resolve_claude_context_window(model)
    surface: str | None = None
    unavailable: Exception | None = None
    try:
        surface = _secondary_surface()
    except (OSError, UnicodeError, ValueError) as exc:
        unavailable = exc
    if surface is not None and harness != surface:
        print(
            f"spawn_ledger.py: invalid harness {harness!r} "
            "(launch_seat_harness_invalid)",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_REFUSED)
    if (
        model is None
        or not _OMP_MODEL_RE.match(model)
        or model == "provider/model"
    ):
        print(
            f"spawn_ledger.py: --model {model!r} is not a pinned secondary "
            "model id (launch_seat_model_unpinned)",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_REFUSED)
    if surface is None:
        _refuse_omp_window(model, f"surfaces unavailable: {unavailable}")
    return _resolve_omp_context_window(model, surface)


def default_stop_tokens(window: int, harness: str) -> int:
    """Return the default STOP threshold for a resolved window, no overrides.

    The launcher applies the same rule: OMP stops at the window capped at
    300,000; Claude stops at 300,000 only for a window of at least 1,000,000
    and at 200,000 otherwise. `harness` must already be validated: every
    caller resolves the window through `resolve_context_window`, which
    refuses a value that is neither `claude` nor the adapter's surface.
    """
    if harness != "claude":
        return min(window, 300_000)
    return 300_000 if window >= 1_000_000 else CONTEXT_LIMIT


def _context_limit_from_window(window: int, harness: str) -> int:
    env_override = os.environ.get("LAUNCH_SEAT_STOP_TOKENS")
    if env_override is not None and env_override != "":
        if not env_override.isdigit() or int(env_override) <= 0:
            print(
                f"spawn_ledger.py: LAUNCH_SEAT_STOP_TOKENS={env_override!r} "
                "is not a positive integer",
                file=sys.stderr,
            )
            raise SystemExit(EXIT_REFUSED)
        return int(env_override)
    return default_stop_tokens(window, harness)


def resolve_context_limit(model: str | None, harness: str = "claude") -> int:
    """Return the model-aware default STOP threshold."""
    return _context_limit_from_window(
        resolve_context_window(model, harness), harness
    )


def resolve_context_rails(
    model: str | None,
    *,
    kind: str = "continuation",
    harness: str = "claude",
    wrap_tokens: int | None = None,
) -> ContextRails:
    """Resolve watcher directives for one model and work kind."""
    window = resolve_context_window(model, harness)
    stop = _context_limit_from_window(window, harness)
    if wrap_tokens is not None:
        if wrap_tokens <= 0:
            raise ValueError("wrap_tokens must be positive")
        if wrap_tokens > window - 60_000:
            raise ValueError(
                "wrap_tokens plus 60000 exceeds the model context window"
            )
    if kind in SELF_CONTAINED_KINDS:
        return ContextRails(None, None)
    if wrap_tokens is not None:
        return ContextRails(wrap_tokens, wrap_tokens + 60_000)
    if (
        kind in ("ROLL", "continuation")
        and window >= 1_000_000
        and not os.environ.get("LAUNCH_SEAT_STOP_TOKENS")
        and stop == 300_000
    ):
        return ContextRails(300_000, 360_000)
    drain = 30_000 if stop == 300_000 else 25_000
    return ContextRails(stop - 2 * drain, stop)


def _sessions_root() -> Path:
    """Resolve the public sessions root only when an OMP consumer needs it."""
    return Path(lane_engine_identity.engine_call("U", "sessions_root", {})["sessions_root"])


class _SessionsDirectory(os.PathLike):
    """Path-compatible public root; passing it through a Claude report is inert."""

    __slots__ = ("_leading_candidate",)

    def __init__(self):
        self._leading_candidate = None

    def glob(self, pattern):
        """Discovery fails closed; an exact session lookup may be unavailable."""
        try:
            root, candidates = _session_listing()
        except (OSError, ValueError, LedgerRefusal):
            # Receipts look up one UUID and report missing transcripts. Discovery
            # must instead propagate failure so launch cannot start unarmed.
            target = re.fullmatch(r"\*/\*_(.+)\.jsonl", pattern)
            if target is None or not CLAUDE_SESSION_ID_RE.fullmatch(target[1]):
                raise
            return
        by_path = {item["path"]: item for item in candidates}
        for path in root.glob(pattern):
            previous = self._leading_candidate
            self._leading_candidate = (path, by_path.get(str(path)))
            try:
                yield path
            finally:
                self._leading_candidate = previous

    def __fspath__(self):
        return str(_sessions_root())

    def __str__(self):
        return str(_sessions_root())

    def __getattr__(self, name):
        return getattr(_sessions_root(), name)

    def __truediv__(self, other):
        return _sessions_root() / other

    def __eq__(self, other):
        return _sessions_root() == other


_SESSIONS_DIR = _SessionsDirectory()


def __getattr__(name: str):
    if name == "SESSIONS_DIR":
        return _SESSIONS_DIR
    raise AttributeError(name)


CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"
CLAUDE_SESSION_ID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)


class ContextReading(NamedTuple):
    """What one launch records about the seat it is launching from."""

    turns: int
    context_tokens: int
    peak_tokens: int
    # (timestamp, tool name, character count) per tool result; never content.
    tool_outputs: tuple = ()


@dataclass
class ClaudeTranscript:
    """A selected Claude transcript that owns its validated descriptor."""

    path: Path
    device: int
    inode: int
    mtime_ns: int
    root: Path | None
    descriptor: int | None = field(repr=False)

    @property
    def name(self) -> str:
        return self.path.name

    def detach_descriptor(self) -> int | None:
        """Transfer descriptor ownership to the caller exactly once."""
        descriptor = self.descriptor
        self.descriptor = None
        return descriptor

    def close(self) -> None:
        """Close an owned descriptor, if it has not already been transferred."""
        descriptor = self.detach_descriptor()
        if descriptor is not None:
            os.close(descriptor)


def read_context(path: Path) -> ContextReading:
    """Read resolved OMP counters; unavailable is never a zero reading."""
    try:
        counters = lane_engine_identity.engine_call(
            "U", "counters", {"path": str(path.resolve(strict=True))}
        )
    except (OSError, ValueError) as exc:
        raise LedgerRefusal(f"secondary context unavailable: {exc}") from exc
    if counters["status"] != "ok":
        raise LedgerRefusal("secondary context unavailable")
    return ContextReading(
        counters["turns"], counters["current_tokens"],
        max(counters["turn_peak_tokens"], counters["compaction_peak_tokens"]),
    )


def _same_claude_file(
    metadata: os.stat_result, *, device: int, inode: int
) -> bool:
    """True only for the same regular file selected by the resolver."""
    return (
        _stat.S_ISREG(metadata.st_mode)
        and metadata.st_dev == device
        and metadata.st_ino == inode
    )


def _note_tool_output(event: dict, names: dict, outputs: list) -> None:
    """Keep each tool call's name and each tool result's size, never its content."""
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if event.get("isSidechain") or not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use":
            names[str(block.get("id"))] = _one_line(str(block.get("name") or ""))[:64]
        elif block.get("type") == "tool_result":
            body = block.get("content")
            parts = body if isinstance(body, list) else [{"text": body}]
            texts = [part.get("text") for part in parts if isinstance(part, dict)]
            size = sum(len(text) for text in texts if isinstance(text, str))
            name = names.get(str(block.get("tool_use_id")), "unknown tool")
            outputs.append((event.get("timestamp"), name, size))


def read_claude_context(transcript: ClaudeTranscript) -> ContextReading | None:
    """The last assistant usage total in a Claude transcript, fail-closed.

    Unlike the legacy OMP reader, one malformed non-blank record invalidates
    the complete reading. A partial reading must never manufacture a STOP from
    a corrupt or truncated transcript.
    """
    descriptor = transcript.detach_descriptor()
    if descriptor is None:
        return None
    try:
        turns = 0
        last_tokens: int | None = None
        names: dict = {}
        outputs: list = []
        with os.fdopen(descriptor, encoding="utf-8") as handle:
            descriptor = None
            for raw in handle:
                line = raw.strip()
                if not line:
                    continue
                if not raw.endswith("\n"):
                    return None
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    return None
                if not isinstance(event, dict):
                    return None
                _note_tool_output(event, names, outputs)
                if event.get("type") != "assistant":
                    continue
                message = event.get("message")
                if not isinstance(message, dict) or message.get("role") != "assistant":
                    return None
                usage = message.get("usage")
                if usage is None:
                    usage = {}
                if not isinstance(usage, dict):
                    return None
                values: list[int] = []
                for key in (
                    "input_tokens",
                    "cache_read_input_tokens",
                    "cache_creation_input_tokens",
                ):
                    value = usage.get(key, 0)
                    if (
                        not isinstance(value, int)
                        or isinstance(value, bool)
                        or value < 0
                    ):
                        return None
                    values.append(value)
                turns += 1
                last_tokens = sum(values)
    except (OSError, UnicodeError, ValueError):
        return None
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if last_tokens is None:
        return None
    return ContextReading(
        turns=turns, context_tokens=last_tokens, peak_tokens=last_tokens,
        tool_outputs=tuple(outputs),
    )


def _claude_resolution_log(message: str) -> None:
    print(f"spawn_ledger.py: claude transcript resolution: {message}", file=sys.stderr)


def _claude_project_slug(cwd: Path) -> str:
    """Claude's projects-directory spelling for an absolute cwd."""
    return str(cwd.resolve()).replace("/", "-")


def _select_claude_transcript(
    candidate: Path, *, root: Path | None = None
) -> tuple[ClaudeTranscript | None, str]:
    """Open and bind a candidate to one validated regular-file descriptor.

    All pathname checks precede ``fstat``. Once the opened descriptor passes
    the type and identity guards, no pathname is reopened or consulted: the
    returned object keeps that exact descriptor alive through parsing.
    """
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None:
        return None, "safety primitive unavailable"
    descriptor: int | None = None
    try:
        candidate_metadata = candidate.stat(follow_symlinks=False)
        if _stat.S_ISLNK(candidate_metadata.st_mode):
            return None, "symlink"
        if not _stat.S_ISREG(candidate_metadata.st_mode):
            return None, "not a file"
        resolved = candidate.resolve(strict=True)
        resolved_root = root.resolve(strict=True) if root is not None else None
        if resolved_root is not None:
            resolved.relative_to(resolved_root)
        resolved_metadata = resolved.stat(follow_symlinks=False)
        if not _same_claude_file(
            resolved_metadata,
            device=candidate_metadata.st_dev,
            inode=candidate_metadata.st_ino,
        ):
            return None, "inconsistent identity"
        flags = os.O_RDONLY | nofollow | getattr(os, "O_CLOEXEC", 0)
        descriptor = os.open(resolved, flags)
        opened_metadata = os.fstat(descriptor)
        if not _same_claude_file(
            opened_metadata,
            device=resolved_metadata.st_dev,
            inode=resolved_metadata.st_ino,
        ):
            return None, "inconsistent identity"
        transcript = ClaudeTranscript(
            path=resolved,
            device=opened_metadata.st_dev,
            inode=opened_metadata.st_ino,
            mtime_ns=opened_metadata.st_mtime_ns,
            root=resolved_root,
            descriptor=descriptor,
        )
        descriptor = None
        return transcript, ""
    except ValueError:
        return None, "outside root"
    except OSError:
        return None, "unavailable"
    finally:
        if descriptor is not None:
            os.close(descriptor)


def resolve_claude_transcript(
    *,
    session_id: str | None,
    cwd: Path,
    environ: dict[str, str] | None = None,
    projects_dir: Path | None = None,
    seat_id: str | None = None,
) -> ClaudeTranscript | None:
    """Resolve this Claude seat's transcript without guessing after bad input."""
    env = os.environ if environ is None else environ
    if seat_id is not None:
        source = "--seat-id"
        _claude_resolution_log(f"trying {source}={seat_id}")
        if CLAUDE_SESSION_ID_RE.fullmatch(seat_id) is None:
            _claude_resolution_log(f"{source} is malformed")
            return None
        override = env.get("CLAUDE_TRANSCRIPT_PATH")
        if override is not None:
            override_id = Path(override).expanduser().stem
            if (
                CLAUDE_SESSION_ID_RE.fullmatch(override_id) is None
                or override_id.lower() != seat_id.lower()
            ):
                raise LedgerRefusal(
                    "CLAUDE_TRANSCRIPT_PATH transcript UUID does not match "
                    "--seat-id "
                    "(spawn_ledger_claude_transcript_seat_id_mismatch)"
                )
        else:
            _claude_resolution_log("CLAUDE_TRANSCRIPT_PATH not set")
            root = CLAUDE_PROJECTS_DIR if projects_dir is None else projects_dir
            try:
                candidates = list(root.glob(f"*/{seat_id}.jsonl"))
            except OSError:
                _claude_resolution_log(f"{source} projects directory unavailable")
                return None
            if len(candidates) != 1:
                detail = (
                    "has no matching transcript"
                    if not candidates
                    else "has multiple matching transcripts"
                )
                _claude_resolution_log(f"{source} {detail}")
                return None
            transcript, failure = _select_claude_transcript(candidates[0], root=root)
            if transcript is None:
                _claude_resolution_log(f"{source} match is unsafe ({failure})")
                return None
            _claude_resolution_log(f"{source} matched {transcript.name}")
            return transcript

    override = env.get("CLAUDE_TRANSCRIPT_PATH")
    if override is not None:
        _claude_resolution_log("trying CLAUDE_TRANSCRIPT_PATH override")
        path = Path(override).expanduser()
        transcript, failure = _select_claude_transcript(path)
        if failure == "symlink":
            _claude_resolution_log(
                "CLAUDE_TRANSCRIPT_PATH matched a symlink; refusing"
            )
            return None
        if failure == "not a file":
            _claude_resolution_log("CLAUDE_TRANSCRIPT_PATH is not a file")
            return None
        if transcript is None:
            _claude_resolution_log("CLAUDE_TRANSCRIPT_PATH unavailable")
            return None
        _claude_resolution_log(
            f"CLAUDE_TRANSCRIPT_PATH matched {transcript.name}"
        )
        return transcript

    _claude_resolution_log("CLAUDE_TRANSCRIPT_PATH not set")
    env_session_id = env.get("CLAUDE_SESSION_ID")
    if env_session_id is not None:
        source = "CLAUDE_SESSION_ID"
        selected_id = env_session_id
    else:
        _claude_resolution_log("CLAUDE_SESSION_ID not set")
        if session_id is not None:
            source = "--session-id"
            selected_id = session_id
        else:
            selected_id = None
            source = ""

    root = CLAUDE_PROJECTS_DIR if projects_dir is None else projects_dir
    project = root / _claude_project_slug(cwd)
    if selected_id is not None:
        _claude_resolution_log(f"trying {source}={selected_id}")
        if CLAUDE_SESSION_ID_RE.fullmatch(selected_id) is None:
            _claude_resolution_log(f"{source} is malformed")
            return None
        candidate = project / f"{selected_id}.jsonl"
        transcript, failure = _select_claude_transcript(candidate, root=project)
        if failure == "symlink":
            _claude_resolution_log(f"{source} matched a symlink; refusing")
            return None
        if failure == "not a file":
            _claude_resolution_log(f"{source} match is not a file")
            return None
        if transcript is None:
            _claude_resolution_log(f"{source} has no matching transcript")
            return None
        _claude_resolution_log(f"{source} matched {transcript.name}")
        return transcript

    _claude_resolution_log("--session-id not set")
    _claude_resolution_log("trying newest-mtime under cwd project")
    selected: ClaudeTranscript | None = None
    try:
        newest_mtime: int | None = None
        newest_is_tied = False
        for candidate in project.glob("*.jsonl"):
            transcript, _ = _select_claude_transcript(candidate, root=project)
            if (
                CLAUDE_SESSION_ID_RE.fullmatch(candidate.stem) is None
                or transcript is None
            ):
                if transcript is not None:
                    transcript.close()
                _claude_resolution_log(
                    "newest-mtime candidates include an unsafe path"
                )
                return None
            if newest_mtime is None or transcript.mtime_ns > newest_mtime:
                if selected is not None:
                    selected.close()
                selected = transcript
                newest_mtime = transcript.mtime_ns
                newest_is_tied = False
            elif transcript.mtime_ns == newest_mtime:
                transcript.close()
                if selected is not None:
                    selected.close()
                    selected = None
                newest_is_tied = True
            else:
                transcript.close()
        if newest_mtime is None:
            _claude_resolution_log("newest-mtime found no transcripts")
            return None
        if newest_is_tied:
            _claude_resolution_log("newest-mtime is tied; transcript unavailable")
            return None
        assert selected is not None
        result = selected
        selected = None
        _claude_resolution_log(f"newest-mtime matched {result.name}")
        return result
    except OSError:
        _claude_resolution_log("newest-mtime project directory unavailable")
        return None
    finally:
        if selected is not None:
            selected.close()


def _run_claude(
    *,
    explicit_reconcile: Path | None = None,
    scratch: Path,
    label: str,
    seat_id: str,
    limit: int,
    diet_limit: int,
    directives: bool,
    growth: bool,
    kind: str = "continuation",
) -> int:
    try:
        session = resolve_claude_transcript(
            session_id=None, cwd=Path.cwd(), seat_id=seat_id
        )
    except LedgerRefusal as refusal:
        print(f"spawn_ledger.py: {refusal}", file=sys.stderr)
        return EXIT_REFUSED
    if session is None:
        print("UNAVAILABLE")
        return EXIT_MISSING
    # The spawn count the budget compares against must include Agent-tool
    # spawns, which leave no launcher call: reconcile from this seat's own
    # transcript before anything is counted.
    reconciled = _run_reconcile(
        scratch,
        explicit_reconcile if explicit_reconcile is not None else session.path,
        own_transcript=session.path,
    )
    if reconciled != EXIT_OK:
        session.close()
        return reconciled
    try:
        reading = read_claude_context(session)
    finally:
        session.close()
    if reading is None:
        print("UNAVAILABLE")
        return EXIT_MISSING
    try:
        lines = record_context(
            scratch,
            reading,
            label=label,
            session_name=session.name,
            bound=BOUND_SELF,
            limit=limit,
            diet_limit=diet_limit,
            directives=directives,
            growth=growth,
            kind=kind,
        )
    except LedgerRefusal as refusal:
        print(f"spawn_ledger.py: {refusal}", file=sys.stderr)
        return EXIT_REFUSED
    for line in lines:
        print(line)
    return EXIT_CROSSED if directives and reading.context_tokens > limit else EXIT_OK


def _cwd_matches(recorded: object, cwd: Path) -> bool:
    """True when a session event's recorded `cwd` is this process's cwd."""
    if not isinstance(recorded, str) or not recorded:
        return False
    if recorded == str(cwd):
        return True
    try:
        return Path(recorded).resolve() == cwd.resolve()
    except OSError:
        return False


def _os_reason(exc: OSError) -> str:
    return exc.strerror or type(exc).__name__


def _sessions_root_not_absent(root: Path) -> str | None:
    """None when an absolute sessions root is proven absent, else why it is not.

    Proven absent: lstat of the root raises FileNotFoundError, the nearest
    existing ancestor is a directory (a live symlink to one counts), and no
    dangling symlink lies between that ancestor and the root. Anything else (a
    permission error, a file where a folder belongs, a dangling symlink, any
    other OSError, or a root that is present) is the reason to refuse.
    """
    try:
        os.lstat(root)
    except FileNotFoundError:
        pass
    except OSError as exc:
        return _os_reason(exc)
    else:
        try:
            if not _stat.S_ISDIR(os.stat(root).st_mode):
                return "sessions root is not a directory"
        except FileNotFoundError:
            return "sessions root is a dangling symlink"
        except OSError as exc:
            return _os_reason(exc)
        return "sessions root is present but its listing is not ok"
    for ancestor in root.parents:
        try:
            metadata = os.lstat(ancestor)
        except FileNotFoundError:
            continue
        except OSError as exc:
            return f"{ancestor}: {_os_reason(exc)}"
        if _stat.S_ISLNK(metadata.st_mode):
            try:
                metadata = os.stat(ancestor)
            except FileNotFoundError:
                return f"{ancestor}: dangling symlink"
            except OSError as exc:
                return f"{ancestor}: {_os_reason(exc)}"
        if not _stat.S_ISDIR(metadata.st_mode):
            return f"{ancestor}: not a directory"
        return None
    return "no ancestor of the sessions root exists"


def _session_listing(
    sessions_dir: Path | None = None, session_id: str | None = None,
) -> tuple[Path, list[dict]]:
    """List OMP session candidates: an absent root lists none, any other failure refuses."""
    request = {} if session_id is None else {"session_id": session_id}
    listing = lane_engine_identity.engine_call("U", "sessions", request)
    root = Path(listing["sessions_root"])
    if not root.is_absolute():
        raise LedgerRefusal(
            f"secondary session listing unavailable: {root}: sessions root is not an absolute path"
        )
    if listing["status"] == "ok":
        candidates = listing["candidates"]
    else:
        reason = _sessions_root_not_absent(root)
        if reason is not None:
            raise LedgerRefusal(f"secondary session listing unavailable: {root}: {reason}")
        candidates = []
    if sessions_dir is not None and sessions_dir.resolve() != root.resolve():
        return root, []
    return root, candidates


def _leading_session_event(path: Path) -> dict | None:
    """Read the active discovery candidate, or obtain a fresh listing."""
    active = _SESSIONS_DIR._leading_candidate
    if active is not None and active[0] == path:
        item = active[1]
    else:
        _, candidates = _session_listing()
        item = next((item for item in candidates if item["path"] == str(path)), None)
    if item is None or item["status"] != "ok":
        return None
    return {
        key: item[source] for source, key in (("session_id", "id"), ("cwd", "cwd"))
        if source in item
    }


def _omp_session_refusal(name: str, detail: str) -> None:
    """Emit one stable, public refusal name for OMP UUID resolution."""
    print(f"spawn_ledger.py: {detail} ({name})", file=sys.stderr)


def resolve_omp_transcript(
    session_id: str, sessions_dir: Path | None = None
) -> Path | None:
    """Resolve one OMP UUID without cwd/mtime fallback or path guessing."""
    if CLAUDE_SESSION_ID_RE.fullmatch(session_id) is None:
        _omp_session_refusal(
            "spawn_ledger_omp_session_id_malformed",
            f"secondary --session-id is malformed: {session_id!r}",
        )
        return None

    try:
        root, candidates = _session_listing(sessions_dir, session_id)
    except (OSError, ValueError, LedgerRefusal):
        candidates = []
    if not candidates:
        _omp_session_refusal(
            "spawn_ledger_omp_session_id_no_match",
            f"secondary --session-id has no matching transcript: {session_id}",
        )
        return None
    if len(candidates) != 1:
        _omp_session_refusal(
            "spawn_ledger_omp_session_id_multiple_matches",
            f"secondary --session-id matched {len(candidates)} transcripts: {session_id}",
        )
        return None

    candidate = candidates[0]
    try:
        if candidate["is_symlink"] or not candidate["is_file"]:
            raise OSError("unsafe file")
        resolved_root = root.resolve(strict=True)
        resolved = Path(candidate["resolved_path"])
        resolved.relative_to(resolved_root)
    except (OSError, ValueError, KeyError):
        _omp_session_refusal(
            "spawn_ledger_omp_session_unsafe",
            f"secondary --session-id matched an unsafe transcript: {session_id}",
        )
        return None

    if candidate["status"] != "ok" or candidate.get("session_id") != session_id:
        _omp_session_refusal(
            "spawn_ledger_omp_session_id_mismatch",
            f"secondary transcript leading session.id does not match: {session_id}",
        )
        return None
    return resolved


def resolve_own_session(cwd: Path, sessions_dir: Path | None = None) -> Path | None:
    """Newest runtime-named transcript for this cwd; failed listings raise."""
    root, candidates = _session_listing(sessions_dir)
    resolved_root = root.resolve()
    best: Path | None = None
    best_mtime: float | None = None
    for item in candidates:
        if (
            item["status"] != "ok" or item["is_symlink"] or not item["is_file"]
            or "resolved_path" not in item or "mtime" not in item
            or not _cwd_matches(item.get("cwd"), cwd)
        ):
            continue
        path = Path(item["resolved_path"])
        try:
            path.relative_to(resolved_root)
        except ValueError:
            continue
        if best_mtime is None or item["mtime"] > best_mtime:
            best, best_mtime = path, item["mtime"]
    return best


def _now() -> _datetime.datetime:
    return _datetime.datetime.now(tz=_datetime.timezone.utc)


def _now_iso() -> str:
    return _now().strftime("%Y-%m-%dT%H:%M:%SZ")


def _one_line(text: str) -> str:
    """Collapse any whitespace — a free-text label cannot forge a ledger line."""
    collapsed = " ".join((text or "").split())
    return collapsed or "-"


def _complete_rows(text: str) -> list[str]:
    """Newline-terminated TSV rows only. A truncated tail is not a row."""
    rows = []
    start = 0
    while True:
        idx = text.find("\n", start)
        if idx < 0:
            break
        rows.append(text[start:idx])
        start = idx + 1
    return rows


def last_directive_token(text: str, label: str, session_name: str) -> str | None:
    """The last DIET-WARN or STOP-AND-HAND-OFF token for (label, session).

    Only complete, newline-terminated directive rows with the full field
    set count. A launch row's session= field binds later directive rows
    for that label. A malformed tail never suppresses a due warning.
    Unreadable prior state is empty text (fail toward printing).
    """
    wanted_label = _one_line(label)
    wanted_session = _one_line(session_name)
    last = None
    current_session = None
    for raw in _complete_rows(text):
        fields = raw.split("\t")
        if len(fields) == 8 and fields[1] == "launch":
            if fields[2] != wanted_label:
                continue
            session_field = fields[7]
            if not session_field.startswith("session="):
                continue
            current_session = session_field[len("session="):]
            continue
        if len(fields) != 6:
            continue
        if fields[1] not in (DIET_WARN_TOKEN, HANDOFF_TOKEN):
            continue
        if fields[2] != wanted_label:
            continue
        if current_session != wanted_session:
            continue
        last = fields[1]
    return last


def format_ledger_lines(
    reading: ContextReading,
    *,
    label: str = "-",
    session_name: str = "-",
    bound: str = BOUND_UNVERIFIED,
    timestamp: str | None = None,
    limit: int = CONTEXT_LIMIT,
    diet_limit: int = DIET_WARN_LIMIT,
    directives: bool = True,
    last_token: str | None = None,
    kind: str = "continuation",
) -> list[str]:
    """The ledger record for one launch: the launch line, plus the hand-off or
    diet-warning line when `reading.peak_tokens` first crosses a threshold
    for this label and session (or the threshold kind changes).

    Only counters and the session file's BASENAME are recorded — never a path
    from the caller's home, and never any transcript content.
    """
    ts = timestamp or _now_iso()
    safe_label = _one_line(label)
    lines = [
        "\t".join(
            [
                ts,
                "launch",
                safe_label,
                f"turns={reading.turns}",
                f"context={reading.context_tokens}",
                f"peak={reading.peak_tokens}",
                f"bound={_one_line(bound)}",
                f"session={_one_line(session_name)}",
            ]
        )
    ]
    if not directives:
        return lines
    if reading.peak_tokens > limit:
        token = HANDOFF_TOKEN
        extra = [
            ts,
            HANDOFF_TOKEN,
            safe_label,
            f"peak={reading.peak_tokens}",
            f"limit={limit}",
            "hand off to a continuation seat before the next launch"
            + (ROLL_WRAP_POINTER if kind in ("ROLL", "continuation") else ""),
        ]
    elif reading.peak_tokens >= diet_limit:
        token = DIET_WARN_TOKEN
        extra = [
            ts,
            DIET_WARN_TOKEN,
            safe_label,
            f"peak={reading.peak_tokens}",
            f"limit={diet_limit}",
            f"seat context diet warning: peak crossed {diet_limit:,} tokens",
        ]
    else:
        return lines
    if token == last_token:
        return lines
    lines.append("\t".join(extra))
    return lines


def growth_warning_lines(
    text: str,
    reading: ContextReading,
    *,
    label: str,
    session_name: str,
    timestamp: str,
) -> list[str]:
    """The GROWTH-WARN rows this launch adds, given the ledger before it.

    Rows are matched by session alone: the watcher and the seat's own calls
    label their rows differently. A GROWTH-WARN row is the mark that stops its
    trigger repeating for its session.
    """
    now = _parse_iso(timestamp)
    if now is None:
        return []
    session = f"session={_one_line(session_name)}"
    earlier: list[tuple[_datetime.datetime, int]] = []
    warned: set[str] = set()
    for raw in _complete_rows(text):
        fields = raw.split("\t")
        if len(fields) == 8 and fields[1] == "launch" and fields[7] == session:
            at = _parse_iso(fields[0])
            peak = fields[5].removeprefix("peak=")
            if at is not None and peak.isdigit():
                earlier.append((at, int(peak)))
        elif len(fields) == 7 and fields[1] == GROWTH_WARN_TOKEN and fields[5] == session:
            warned.add(fields[3])

    due = []
    recent = [(peak, at) for at, peak in earlier if now - at <= GROWTH_RISE_WINDOW]
    if recent:
        lowest, since = min(recent)
        rise = reading.peak_tokens - lowest
        if rise >= GROWTH_RISE_TOKENS:
            due.append(("rise", since, f"context rose {rise:,} tokens within 3 minutes"))
    first = earlier[0][0] if earlier else now
    if reading.peak_tokens >= GROWTH_YOUNG_TOKENS and now - first <= GROWTH_YOUNG_WINDOW:
        due.append((
            "young", first,
            f"context reached {reading.peak_tokens:,} tokens within 15 minutes "
            "of this session's first reading",
        ))

    lines = []
    for trigger, since, what in due:
        if f"trigger={trigger}" in warned:
            continue
        message = f"{what}: {GROWTH_ADVICE}"
        outputs = [
            (size, name)
            for stamp, name, size in reading.tool_outputs
            if (at := _parse_iso(stamp)) is not None and at >= since
        ]
        if outputs:
            size, name = max(outputs)
            message += f"; largest tool output since then: {name}, {size:,} characters"
        lines.append("\t".join([
            timestamp, GROWTH_WARN_TOKEN, _one_line(label), f"trigger={trigger}",
            f"peak={reading.peak_tokens}", session, message,
        ]))
    return lines


class LedgerRefusal(Exception):
    """The ledger path is not something this helper will append to."""


def check_scratch_dir(scratch: Path) -> None:
    """Raise `LedgerRefusal` unless `scratch` can be treated as a scratch dir.

    D7 stands: a sitting scratch dir has no fixed root — the real ones live
    under `/private/tmp/…` and a test's under `/var/folders/…` — so there is
    no allowed root to contain it against. "No fixed root" is not "no checks",
    though: the filesystem root, the caller's home and a checkout (anything
    holding a `.git`) are never a sitting's scratch dir, and appending a
    ledger into one is a mistake worth refusing rather than performing.
    """
    if scratch == Path(scratch.anchor):
        raise LedgerRefusal(f"refusing the filesystem root as a scratch dir: {scratch}")
    if scratch == Path.home().resolve():
        raise LedgerRefusal(f"refusing HOME as a scratch dir: {scratch}")
    if (scratch / ".git").exists():
        raise LedgerRefusal(
            f"refusing a repository checkout as a scratch dir (holds .git): {scratch}"
        )


def resolve_seat_id(explicit: str | None, scratch: Path) -> str:
    """Resolve the launcher's seat UUID without consulting process cwd."""
    if explicit is not None:
        source = "--seat-id"
        seat_id = explicit
    else:
        receipt = scratch / "watcher.ready"
        descriptor: int | None = None
        try:
            nofollow = getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(
                receipt, os.O_RDONLY | nofollow | getattr(os, "O_CLOEXEC", 0)
            )
            if not _stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise OSError("not a regular file")
            payload = os.read(descriptor, 4097)
        except OSError as exc:
            raise LedgerRefusal(
                "missing seat id: pass --seat-id or use the launcher's watch "
                "scratch (spawn_ledger_seat_id_missing)"
            ) from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LedgerRefusal(
                "watcher.ready cannot supply a seat id "
                "(spawn_ledger_seat_identity_invalid)"
            ) from exc
        fields = text.rstrip("\n").split("\t")
        try:
            recorded_scratch = Path(fields[2]).resolve(strict=True)
        except (IndexError, OSError) as exc:
            raise LedgerRefusal(
                "watcher.ready cannot supply a seat id "
                "(spawn_ledger_seat_identity_invalid)"
            ) from exc
        if (
            len(payload) > 4096
            or len(fields) != 5
            or "\n" in text.rstrip("\n")
            or recorded_scratch != scratch
        ):
            raise LedgerRefusal(
                "watcher.ready cannot supply a seat id "
                "(spawn_ledger_seat_identity_invalid)"
            )
        source = "watcher.ready field 2"
        seat_id = fields[1]
    if CLAUDE_SESSION_ID_RE.fullmatch(seat_id) is None:
        raise LedgerRefusal(
            f"{source} is not a UUID (spawn_ledger_seat_id_malformed)"
        )
    return seat_id.lower()

def _write_full(fd: int, payload: bytes) -> None:
    """Write `payload` to `fd` in full, looping over any short write (F1).

    POSIX permits `os.write` to write FEWER bytes than requested even for a
    local regular file (an interrupted syscall, a resource limit); a single
    unchecked call can silently truncate the line this exists to protect
    (proved by a monkeypatched short-write stub in the test suite). A `write`
    returning `<= 0` without raising is treated as a fault, not a valid
    "wrote nothing" — looping on that would spin forever.
    """
    view = memoryview(payload)
    total = len(view)
    written = 0
    while written < total:
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError(f"os.write returned {n} without raising")
        written += n


def _atomic_append(path: Path, payload: bytes, *, refusal_noun: str = "ledger") -> None:
    """Append `payload` to `path` as ONE atomic write; appended TO, never
    THROUGH (CV11 — the #358 CU1-sonnet-r1 / CU1-codex-r1 collision).

    Two hardenings, both load-bearing under concurrent callers:

    1. The write is a SINGLE logical `os.write` attempt carrying the complete
       payload (`_write_full` loops only on a short write, never splits the
       payload into independently-scheduled writes), so its bytes cannot be
       torn apart mid-record by another process's write to the same file.
       `O_APPEND` already gives atomic positioning for a single write on a
       local filesystem — no caller can ever land between another caller's
       offset-claim and its bytes.
    2. An exclusive `fcntl.flock` brackets the write, so two callers queued
       on the same file cannot even have their two SEPARATE `os.write` calls
       land back-to-back with no ordering guarantee between "claim the lock"
       and "see the whole prior record" — belt-and-suspenders for platforms
       or filesystems where (1) alone is weaker than POSIX-local semantics.

    A pre-existing target that is a symlink (or anything other than a
    regular file) is refused rather than followed, and the open itself
    carries `O_NOFOLLOW` and `O_NONBLOCK` so a FIFO cannot hang the open.

    A write-time `OSError` (ENOSPC, a failed retry after a short write, etc.)
    OR a lock-time `OSError` (ENOTSUP/EOPNOTSUPP/ENOLCK on a lock-less mount)
    is caught here and re-raised as `LedgerRefusal` (D5, extended per review
    round 2) — the SAME refusal shape as an open-time failure — so no caller
    of `_atomic_append` ever sees a raw, uncaught `OSError` out of what is
    documented everywhere else as a binary "wrote the line, or refused and
    wrote nothing new" contract. A failure to RELEASE the lock after a
    successful write is not raised (there is nothing left to refuse — the
    line already landed); it is swallowed rather than masking that success.
    """
    try:
        stat = path.lstat()
    except FileNotFoundError:
        stat = None
    if stat is not None:
        if _stat.S_ISLNK(stat.st_mode):
            raise LedgerRefusal(
                f"refusing to append through a symlink at {path} "
                f"(the {refusal_noun} is written to, never through)"
            )
        if not _stat.S_ISREG(stat.st_mode):
            raise LedgerRefusal(f"refusing {path}: not a regular file")
    flags = (
        os.O_WRONLY
        | os.O_APPEND
        | os.O_CREAT
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    with _locked_current_file(path, flags) as fd:
        try:
            _write_full(fd, payload)
        except OSError as exc:
            raise LedgerRefusal(
                f"refusing {path}: write failed: {exc}"
            ) from exc


@contextmanager
def _locked_current_file(path: Path, flags: int):
    """Lock the inode currently named by path, retrying after a replacement."""
    while True:
        try:
            fd = os.open(path, flags, 0o644)
        except OSError as exc:
            raise LedgerRefusal(f"refusing {path}: {exc.strerror}") from exc
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError as exc:
                raise LedgerRefusal(f"refusing {path}: lock failed: {exc}") from exc
            try:
                opened = os.fstat(fd)
            except OSError as exc:
                raise LedgerRefusal(f"refusing {path}: stat failed: {exc}") from exc
            if not _stat.S_ISREG(opened.st_mode):
                raise LedgerRefusal(f"refusing {path}: not a regular file")
            try:
                current = path.lstat()
            except OSError as exc:
                raise LedgerRefusal(f"refusing {path}: stat failed: {exc}") from exc
            if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
                continue
            try:
                yield fd
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass  # do not mask a completed write
            return
        finally:
            os.close(fd)


@contextmanager
def _locked_spawn_file(path: Path):
    """Hold the appenders' flock from the reconciliation read through its writes."""
    try:
        stat = path.lstat()
    except FileNotFoundError:
        stat = None
    if stat is not None and _stat.S_ISLNK(stat.st_mode):
        raise LedgerRefusal(
            f"refusing to rewrite through a symlink at {path} "
            "(the spawn ledger is written to, never through)"
        )
    if stat is not None and not _stat.S_ISREG(stat.st_mode):
        raise LedgerRefusal(f"refusing {path}: not a regular file")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    with _locked_current_file(path, flags) as fd:
        yield fd


def _atomic_replace(fd: int, path: Path, lines: list[str]) -> None:
    """Write a sibling file completely before replacing the locked ledger."""
    temporary: str | None = None
    try:
        payload = "".join(line + "\n" for line in lines).encode("utf-8")
        temp_fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            os.fchmod(temp_fd, _stat.S_IMODE(os.fstat(fd).st_mode))
            _write_full(temp_fd, payload)
            os.fsync(temp_fd)
        finally:
            os.close(temp_fd)
        os.replace(temporary, path)
        temporary = None
    except OSError as exc:
        raise LedgerRefusal(f"refusing {path}: rewrite failed: {exc}") from exc
    finally:
        if temporary is not None:
            os.unlink(temporary)


def append_ledger(scratch: Path, lines: list[str]) -> Path:
    """Append `lines` to `<scratch>/context.tsv`, creating the file if absent.

    One launch's lines (the `launch` line, plus an optional `STOP-AND-HAND-OFF`
    or `DIET-WARN` line) go out as a single `_atomic_append` payload, not one
    `os.write` per line — a concurrent seat's own record can no longer land
    between them.
    """
    path = scratch / LEDGER_NAME
    payload = "".join(line + "\n" for line in lines).encode("utf-8")
    _atomic_append(path, payload, refusal_noun="ledger")
    return path


def _read_fd_bytes(fd: int) -> bytes:
    """Read the whole descriptor. Any fault returns empty (fail toward printing)."""
    try:
        os.lseek(fd, 0, os.SEEK_SET)
    except OSError:
        return b""
    chunks: list[bytes] = []
    while True:
        try:
            piece = os.read(fd, 65536)
        except BlockingIOError:
            break
        except OSError:
            return b""
        if not piece:
            break
        chunks.append(piece)
    return b"".join(chunks)


def _open_denied_by_permissions(exc: LedgerRefusal) -> bool:
    """True when the guarded open itself was refused by file permissions."""
    cause = exc.__cause__
    if not isinstance(cause, OSError):
        return False
    if cause.errno not in (errno.EACCES, errno.EPERM):
        return False
    message = str(exc)
    return (
        ": lock failed:" not in message
        and ": stat failed:" not in message
        and ": write failed:" not in message
    )


def record_context(
    scratch: Path,
    reading: ContextReading,
    *,
    label: str = "-",
    session_name: str = "-",
    bound: str = BOUND_UNVERIFIED,
    timestamp: str | None = None,
    limit: int = CONTEXT_LIMIT,
    diet_limit: int = DIET_WARN_LIMIT,
    directives: bool = True,
    growth: bool = True,
    kind: str = "continuation",
) -> list[str]:
    """Format and append one launch under a single exclusive lock.

    Prior directive state is read through the same no-follow, non-blocking,
    regular-file descriptor the append uses. If that state cannot be read
    safely, the warning prints. A truncated tail never fuses with the new
    record: the payload starts on a new line. If the read-write open is
    denied by permissions, retry append-only, treat prior state as unknown,
    and start the payload on a new line whenever the ledger is nonempty.
    """
    path = scratch / LEDGER_NAME
    try:
        st = path.lstat()
    except FileNotFoundError:
        st = None
    if st is not None:
        if _stat.S_ISLNK(st.st_mode):
            raise LedgerRefusal(
                f"refusing to append through a symlink at {path} "
                "(the ledger is written to, never through)"
            )
        if not _stat.S_ISREG(st.st_mode):
            raise LedgerRefusal(f"refusing {path}: not a regular file")
    shared_flags = (
        os.O_APPEND
        | os.O_CREAT
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    with ExitStack() as stack:
        readable = True
        try:
            fd = stack.enter_context(
                _locked_current_file(path, os.O_RDWR | shared_flags)
            )
        except LedgerRefusal as exc:
            if not _open_denied_by_permissions(exc):
                raise
            readable = False
            fd = stack.enter_context(
                _locked_current_file(path, os.O_WRONLY | shared_flags)
            )
        if readable:
            raw = _read_fd_bytes(fd)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = ""
            needs_separator = bool(raw) and not raw.endswith(b"\n")
        else:
            # The tail cannot be read, so it cannot be proven newline-terminated.
            # Any nonempty ledger (or one whose size cannot be read) gets a
            # leading newline; an empty line between rows is harmless, a fused
            # row is not.
            text = ""
            try:
                needs_separator = os.fstat(fd).st_size > 0
            except OSError:
                needs_separator = True
        last_token = last_directive_token(text, label, session_name)
        stamp = timestamp or _now_iso()
        lines = format_ledger_lines(
            reading,
            label=label,
            session_name=session_name,
            bound=bound,
            timestamp=stamp,
            limit=limit,
            diet_limit=diet_limit,
            directives=directives,
            last_token=last_token,
            kind=kind,
        )
        # Growth rows have their own switch: a work kind with no hard rails still
        # gets them. With no prior rows to read, neither trigger can be judged.
        # They are added here so no directive's early return can drop them.
        if growth and readable:
            lines += growth_warning_lines(
                raw.decode("utf-8", errors="replace"),
                reading,
                label=label,
                session_name=session_name,
                timestamp=stamp,
            )
        payload = "".join(line + "\n" for line in lines).encode("utf-8")
        if needs_separator:
            payload = b"\n" + payload
        try:
            _write_full(fd, payload)
        except OSError as exc:
            raise LedgerRefusal(
                f"refusing {path}: write failed: {exc}"
            ) from exc
        return lines


def _one_physical_line(text: str) -> str:
    """Collapse embedded newlines only, leaving tabs untouched.

    Distinct from `_one_line` (which collapses ALL whitespace for a free-text
    label): a `spawns.tsv` row is itself tab-separated fields the caller
    already built, so tabs are load-bearing structure, not incidental
    whitespace. Only `\\n`/`\\r` are collapsed — a label field forging an
    embedded newline could otherwise turn one `--spawn-line` call into two
    physical lines.

    A trailing (or leading) line terminator is STRIPPED, not collapsed into a
    phantom empty token (F3): `"a\\tb\\tc\\n".split("\\n")` yields a trailing
    `""` element, and joining that back in with a space would append a
    forged space to the caller's own last TSV field — corrupting exactly the
    kind of row this row exists to keep intact. An embedded terminator in the
    MIDDLE of the text still becomes a single space, unchanged.
    """
    normalised = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not normalised:
        return ""
    return " ".join(normalised.split("\n"))


def resolve_parent_session(
    explicit: str | None = None,
    session_id: str | None = None,
    environ: dict[str, str] | None = None,
) -> str:
    """The calling seat's own session id, or `unknown`.

    Order: an explicit `--parent-session`, `CLAUDE_SESSION_ID`,
    `CLAUDE_CODE_SESSION_ID` (exported by Claude Code to Bash tool calls),
    then `--session-id`. A set but malformed explicit value is refused
    (`LedgerRefusal`); a malformed environment or `--session-id` candidate is
    skipped and resolution continues down the list. `unknown` only when no
    candidate is a UUID.
    """
    env = os.environ if environ is None else environ
    if explicit is not None:
        if CLAUDE_SESSION_ID_RE.fullmatch(explicit):
            return explicit.lower()
        raise LedgerRefusal("refusing a --parent-session that is not a session id")
    for candidate in (
        env.get("CLAUDE_SESSION_ID"),
        env.get("CLAUDE_CODE_SESSION_ID"),
        session_id,
    ):
        if candidate and CLAUDE_SESSION_ID_RE.fullmatch(candidate):
            return candidate.lower()
    return PARENT_UNKNOWN


def append_spawn_line(scratch: Path, line: str, parent: str | None = None) -> Path:
    """Append ONE complete line to `<scratch>/spawns.tsv`, atomically.

    The atomic replacement for the by-hand `printf ... >> spawns.tsv` a seat
    used to run in its own shell alongside its launch — two such `printf`s
    from two concurrent seats could interleave into one garbled row (#358,
    CU1-sonnet-r1 / CU1-codex-r1). `line` is collapsed to one physical line
    (`_one_physical_line`) and appended via the same `_atomic_append` primitive
    `context.tsv` uses: a single `os.write` under an exclusive `fcntl.flock`.

    An empty or whitespace-only `line` is refused (F3), not written as a
    blank row: a blank line still counts as one launch to
    `close_records_rail.check_spawn_ledger`'s line-count tally, inflating it
    against a stamp that never claimed that launch.
    """
    path = scratch / SPAWNS_LEDGER_NAME
    safe = _one_physical_line(line)
    if not safe.strip():
        raise LedgerRefusal(
            "refusing to append a blank spawn line (nothing to append)"
        )
    fields = safe.split("\t")
    fields = [
        field
        for index, field in enumerate(fields)
        if not (
            field.startswith("child=")
            and index != len(fields) - 1
        )
    ]
    safe = "\t".join(fields)
    embedded_indexes = [
        index for index, field in enumerate(fields) if field.startswith("parent=")
    ]
    embedded = [fields[index][len("parent="):] for index in embedded_indexes]
    child_at_end = (
        len(fields) >= 2
        and fields[-1].startswith("child=")
        and fields[-2].startswith("parent=")
    )
    ok_parent = fields[-1].startswith("parent=") or child_at_end
    stray_child = any(f.startswith("child=") for f in fields) and not child_at_end
    if stray_child or (embedded and not ok_parent):
        raise LedgerRefusal(
            "refusing a spawn line with parent=/child= outside the trailing "
            "parent=[/child=] suffix"
        )
    if len(embedded) > 1:
        raise LedgerRefusal("refusing a spawn line with more than one parent= field")
    if embedded:
        value = embedded[0]
        if value != PARENT_UNKNOWN and not CLAUDE_SESSION_ID_RE.fullmatch(value):
            raise LedgerRefusal(
                f"refusing a spawn line whose parent= value is neither a session id nor {PARENT_UNKNOWN}"
            )
        if (
            parent is not None
            and parent != PARENT_UNKNOWN
            and value != PARENT_UNKNOWN
            and value.lower() != parent
        ):
            raise LedgerRefusal(
                "refusing a spawn line whose parent= differs from the resolved parent session"
            )
        if parent is not None and parent != PARENT_UNKNOWN and value == PARENT_UNKNOWN:
            fields[embedded_indexes[0]] = f"parent={parent}"
            safe = "\t".join(fields)
    elif parent is not None:
        safe = f"{safe}\tparent={parent}"
    _atomic_append(path, (safe + "\n").encode("utf-8"), refusal_noun="spawn ledger")
    return path


def _is_under_sessions(resolved: Path) -> bool:
    """True when an already-resolved path sits inside the sessions directory.

    Copied from `omp_error_ledger._is_under_sessions` (CM9's D3) rather than
    re-derived: *resolved* must ALREADY be the output of a single
    `Path.resolve()`, and this function must not resolve again — resolving a
    second time reopens the symlink-swap window the guard exists to close.
    """
    sessions = _sessions_root().resolve()
    try:
        resolved.relative_to(sessions)
    except ValueError:
        return False
    return True


def _run_spawn_line(raw_scratch: Path, line: str, parent: str | None = None) -> int:
    """The `--spawn-line` mode: resolve `raw_scratch` the same way the
    context-ledger path does, then append `line` to `spawns.tsv` atomically.

    A standalone branch, not folded into the context-ledger flow below: it
    shares the scratch-dir resolution and refusal shape (so the same paths
    are refused for the same reasons) but touches no session and writes no
    `context.tsv` line — the two ledgers stay independent actions.
    """
    try:
        scratch = raw_scratch.expanduser().resolve(strict=True)
    except OSError:
        print(f"spawn_ledger.py: no such scratch dir: {raw_scratch}", file=sys.stderr)
        return EXIT_REFUSED
    if not scratch.is_dir():
        print(f"spawn_ledger.py: scratch is not a directory: {raw_scratch}", file=sys.stderr)
        return EXIT_REFUSED
    try:
        check_scratch_dir(scratch)
    except LedgerRefusal as refusal:
        print(f"spawn_ledger.py: {refusal}", file=sys.stderr)
        return EXIT_REFUSED
    try:
        append_spawn_line(scratch, line, parent)
    except LedgerRefusal as refusal:
        print(f"spawn_ledger.py: {refusal}", file=sys.stderr)
        return EXIT_REFUSED
    return EXIT_OK


RECONCILE_MATCH_SECONDS = 600
# A background Agent call with no child transcript and no completion result
# is deferred so its row is not written from the bare launch; past
# DEFERRED_EXPIRY_SECONDS it is written anyway as a deferred-expired alias
# row (the launch budget must not silently drop the launch), and a later
# resolution upgrades that row in place.
DEFERRED_EXPIRY_SECONDS = 6 * 60 * 60
DEFERRED_EXPIRED_NOTE = "note=deferred-expired"
AGENT_TOOL_NAMES = frozenset({"Agent", "Task"})
_SERVED_MODEL_RE = re.compile(r"claude-(?:sonnet|opus|haiku)-[a-z0-9](?:[a-z0-9.\-]*[a-z0-9])?")


def _agent_kind(subagent_type: object) -> str:
    """`agent-build` for a builder, else `agent-review(<subagent type>)`."""
    verbatim = _one_line(str(subagent_type or "")).strip() or "unspecified"
    if verbatim.lower() == "builder":
        return "agent-build"
    return f"agent-review({verbatim})"


def _kind_base(kind: str) -> str:
    """The kind without its parenthetical: `agent-review(x)` -> `agent-review`."""
    return kind.split("(", 1)[0]


def _parse_iso(text: object) -> _datetime.datetime | None:
    if not isinstance(text, str):
        return None
    try:
        parsed = _datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_datetime.timezone.utc)
    return parsed


def _result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(part.get("text", "")) for part in content if isinstance(part, dict)
        )
    return ""


_AGENT_NAME_RE = re.compile(r'"name"\s*:\s*"(?:Agent|Task)"')


def _line_may_hold_agent_call(raw: str) -> bool:
    if _AGENT_NAME_RE.search(raw):
        return True
    return "tool_use" in raw and ('"Agent"' in raw or '"Task"' in raw)


def read_agent_calls(transcript: Path) -> tuple[list[dict], int]:
    """Every distinct Agent/Task call in a Claude transcript, in order.

    Assistant messages are deduped by `message.id` (a message is repeated over
    several lines and each line may carry only some of its blocks), so a call
    is counted once per (message id, tool_use id). Unparseable lines and
    sub-agent records are skipped. Returns `(calls, skipped_lines)`, where
    `skipped_lines` counts malformed JSONL lines; a malformed line that looks
    like an Agent tool call raises `LedgerRefusal` (the count would be partial).
    """
    calls: list[dict] = []
    by_id: dict[str, dict] = {}
    seen: set[tuple[str, str]] = set()
    skipped = 0
    with transcript.open(encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                if _line_may_hold_agent_call(raw):
                    raise LedgerRefusal(
                        f"refusing {transcript}: a malformed transcript line "
                        "holds an Agent tool call, so the spawn count would be partial"
                    )
                skipped += 1
                continue
            if not isinstance(event, dict) or event.get("isSidechain") is True:
                continue
            message = event.get("message")
            if not isinstance(message, dict) or not isinstance(
                message.get("content"), list
            ):
                continue
            if event.get("type") == "user":
                for block in message["content"]:
                    if (
                        isinstance(block, dict)
                        and block.get("type") == "tool_result"
                        and block.get("tool_use_id") in by_id
                    ):
                        call = by_id[block["tool_use_id"]]
                        result = _result_text(block.get("content"))
                        call["result"] = result
                        call["finished"] = not (
                            call["background"]
                            and result.startswith("Async agent launched successfully")
                        )
                continue
            if event.get("type") != "assistant":
                continue
            message_id = str(message.get("id") or "")
            for block in message["content"]:
                if (
                    not isinstance(block, dict)
                    or block.get("type") != "tool_use"
                    or block.get("name") not in AGENT_TOOL_NAMES
                ):
                    continue
                if not isinstance(block.get("id"), str) or not block["id"]:
                    raise LedgerRefusal(
                        f"refusing {transcript}: an Agent tool call has a "
                        "missing or empty id, so it cannot be deduplicated"
                    )
                key = (message_id, block["id"])
                if key in seen:
                    continue
                seen.add(key)
                arguments = block.get("input")
                arguments = arguments if isinstance(arguments, dict) else {}
                call = {
                    "id": block["id"],
                    "timestamp": event.get("timestamp"),
                    "subagent_type": arguments.get("subagent_type"),
                    "description": arguments.get("description"),
                    "model": arguments.get("model"),
                    "background": arguments.get("run_in_background") is True,
                    "result": "",
                    "finished": False,
                }
                calls.append(call)
                by_id[block["id"]] = call
    return calls, skipped


def _call_model(call: dict, served_model: str | None = None) -> str:
    if served_model and _SERVED_MODEL_RE.fullmatch(served_model):
        return served_model
    model = _one_line(str(call.get("model") or "")) if call.get("model") else ""
    if not model:
        return "unspecified"
    if model in {"sonnet", "opus", "haiku"}:
        for served in _SERVED_MODEL_RE.findall(call.get("result") or ""):
            if model in served:
                return served
    return model


_MODEL_FAMILIES = ("sonnet", "opus", "haiku")
_MODEL_PLACEHOLDERS = frozenset(
    {"", "-", "--", "?", "n/a", "na", "none", "null", "unknown", "unspecified"}
)


def _model_family(model: str) -> str | None:
    tokens = set(re.split(r"[^a-z0-9]+", model))
    found = [family for family in _MODEL_FAMILIES if family in tokens]
    return found[0] if len(found) == 1 else None


def _models_compatible(row_model: str, call_model: str) -> bool:
    """Equal model ids, or a bare family name against an id of that family.

    An empty or placeholder model (`-`, `unspecified`, ...) never matches, and
    nothing is compared as a raw substring.
    """
    row_model, call_model = row_model.strip().lower(), call_model.strip().lower()
    if row_model in _MODEL_PLACEHOLDERS or call_model in _MODEL_PLACEHOLDERS:
        return False
    if row_model == call_model:
        return True
    if row_model in _MODEL_FAMILIES or call_model in _MODEL_FAMILIES:
        family = _model_family(row_model)
        return family is not None and family == _model_family(call_model)
    return False


def _subagent_transcript_model(
    path: Path, agent_id: str, parent: str
) -> tuple[bool, str | None]:
    """Validate the child transcript and return its served model id, if any."""
    if parent == PARENT_UNKNOWN:
        return False, None
    try:
        with path.open("rb") as handle:
            first = json.loads(handle.readline().decode("utf-8"))
            if not isinstance(first, dict):
                return False, None
            session = first.get("sessionId")
            if (
                first.get("agentId") != agent_id
                or not isinstance(session, str)
                or session.lower() != parent
            ):
                return False, None
            message = first.get("message")
            model = message.get("model") if isinstance(message, dict) else None
            if isinstance(model, str) and _SERVED_MODEL_RE.fullmatch(model):
                return True, model
            while True:
                raw = handle.readline()
                try:
                    raw = raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                if not raw:
                    break
                if not raw.strip():
                    continue
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                message = event.get("message") if isinstance(event, dict) else None
                model = message.get("model") if isinstance(message, dict) else None
                if isinstance(model, str) and _SERVED_MODEL_RE.fullmatch(model):
                    return True, model
    except (OSError, ValueError):
        return False, None
    return True, None


def _child_agents(transcript: Path, parent: str) -> dict[str, tuple[str, str | None]]:
    """`tool_use id -> (agent id, served model)` for verified sub-agents.

    Sub-agent transcripts live at `<session>/subagents/agent-<id>.jsonl` with a
    sibling `agent-<id>.meta.json` naming the spawning call's `toolUseId`. A
    meta without its transcript, an unreadable meta, or a transcript whose first
    line does not carry that `agentId` and the `parent` session, contributes
    nothing.
    """
    directory = transcript.with_suffix("") / "subagents"
    found: dict[str, tuple[str, str | None]] = {}
    try:
        metas = sorted(directory.glob("agent-*.meta.json"))
    except OSError:
        return found
    for meta in metas:
        agent_id = meta.name[len("agent-"):-len(".meta.json")]
        child_path = directory / f"agent-{agent_id}.jsonl"
        if not agent_id or not child_path.is_file():
            continue
        valid, served_model = _subagent_transcript_model(
            child_path, agent_id, parent
        )
        if not valid:
            continue
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        tool_use_id = data.get("toolUseId") if isinstance(data, dict) else None
        if isinstance(tool_use_id, str) and tool_use_id:
            found.setdefault(tool_use_id, (agent_id, served_model))
    return found


def _deferred_expired(call: dict) -> bool:
    """True past `DEFERRED_EXPIRY_SECONDS` since the call was issued.

    A call whose timestamp is missing or unparsable has no known age, so it
    is never treated as expired — deferring is the safe side there.
    """
    when = _parse_iso(call["timestamp"])
    if when is None:
        return False
    return (_now() - when).total_seconds() >= DEFERRED_EXPIRY_SECONDS


def _upgrade_deferred_expired_rows(
    rows: list[list[str]], children: dict[str, tuple[str, str | None]]
) -> bool:
    """Rewrite a deferred-expired row in place once its call resolves.

    A deferred-expired row carries the alias model, `model_source=call` and
    `note=deferred-expired`, and no child field. When the child transcript
    later appears and names a served model (the same `agent=` key), the row
    is upgraded in place to the served model with the `child=` attribution —
    the alias source and the note are dropped. Returns True when any row was
    rewritten.
    """
    served: dict[str, tuple[str, str]] = {
        call_id: child
        for call_id, child in children.items()
        if child[1] is not None
    }
    if not served:
        return False
    changed = False
    for row in rows:
        if len(row) < 6 or row[-1] != DEFERRED_EXPIRED_NOTE:
            continue
        key = next((f for f in row if f.startswith("agent=")), None)
        child = served.get(key[len("agent="):]) if key else None
        if child is None:
            continue
        child_field = f"child={child[0]}"
        row.pop()
        row[2] = child[1]
        if "model_source=call" in row:
            row[row.index("model_source=call")] = child_field
        else:
            row.append(child_field)
        changed = True
    return changed


def reconcile_spawns(scratch: Path, transcript: Path) -> tuple[int, int, int]:
    """Append the transcript's unledgered Agent calls to `spawns.tsv`.

    Returns `(appended, total_lines, skipped_transcript_lines)`. Raises `LedgerRefusal` if the ledger
    cannot be appended to.
    """
    calls, skipped = read_agent_calls(transcript)
    parent = (
        transcript.stem.lower()
        if CLAUDE_SESSION_ID_RE.fullmatch(transcript.stem)
        else PARENT_UNKNOWN
    )
    children = _child_agents(transcript, parent)
    path = scratch / SPAWNS_LEDGER_NAME
    with _locked_spawn_file(path) as fd:
        rows: list[list[str]] = []
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            with os.fdopen(os.dup(fd), "r", encoding="utf-8") as reader:
                text = reader.read()
        except (OSError, UnicodeError) as exc:
            raise LedgerRefusal(f"refusing {path}: read failed: {exc}") from exc
        for line in text.splitlines():
            if line.strip():
                rows.append(line.split("\t"))
        keyed = {
            field[len("agent="):] for row in rows for field in row if field.startswith("agent=")
        }
        hand = [
            row
            for row in rows
            if not any(field.startswith("agent=") for field in row)
        ]
        claimed: set[int] = set()
        payload_rows: list[str] = []
        upgrades = _upgrade_deferred_expired_rows(rows, children)
        for call in calls:
            kind = _agent_kind(call["subagent_type"])
            child = children.get(call["id"])
            deferred_expired = False
            if call["background"] and not call["finished"] and child is None:
                if not _deferred_expired(call):
                    continue
                deferred_expired = True
            if child and child[1] is None and not call["finished"]:
                continue
            if call["id"] in keyed:
                continue
            fallback_to_call = child is not None and child[1] is None
            model = _call_model(call, child[1] if child else None)
            when = _parse_iso(call["timestamp"])
            matched = None
            for index, row in enumerate(hand):
                if index in claimed or not any(
                    field.startswith("kind=") and _kind_base(field[5:]) == _kind_base(kind)
                    for field in row
                ):
                    continue
                if len(row) < 3 or not _models_compatible(row[2], model):
                    continue
                row_when = _parse_iso(row[0])
                if (
                    when is None
                    or row_when is None
                    or abs((when - row_when).total_seconds()) > RECONCILE_MATCH_SECONDS
                ):
                    continue
                matched = index
                break
            if matched is not None:
                claimed.add(matched)
                continue
            stamp = (
                when.astimezone(_datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                if when is not None
                else _now_iso()
            )
            label = _one_line(
                f"agent:{call['subagent_type'] or '-'} {call['description'] or ''}"
            )
            fields = [stamp, label, model, f"kind={kind}", f"agent={call['id']}"]
            fields.append(f"parent={parent}")
            if child:
                fields.append(f"child={child[0]}")
            if fallback_to_call or deferred_expired:
                fields.append("model_source=call")
            if deferred_expired:
                fields.append(DEFERRED_EXPIRED_NOTE)
            payload_rows.append("\t".join(fields))
        if upgrades:
            _atomic_replace(fd, path, ["\t".join(row) for row in rows] + payload_rows)
        elif payload_rows:
            try:
                os.lseek(fd, 0, os.SEEK_END)
                _write_full(fd, "".join(row + "\n" for row in payload_rows).encode("utf-8"))
            except OSError as exc:
                raise LedgerRefusal(f"refusing {path}: write failed: {exc}") from exc
        return len(payload_rows), len(rows) + len(payload_rows), skipped


def _run_reconcile(
    scratch: Path, raw_transcript: Path, *, own_transcript: Path | None = None
) -> int:
    """Reconcile before the launch check; EXIT_OK or a refusal/missing code.

    With `own_transcript` (the seat's resolved transcript) an explicit path
    that is a different file is refused by name.
    """
    try:
        transcript = raw_transcript.expanduser().resolve(strict=True)
        if not transcript.is_file():
            raise OSError("not a regular file")
    except OSError:
        print(
            f"spawn_ledger.py: no such transcript: {raw_transcript}",
            file=sys.stderr,
        )
        return EXIT_MISSING
    if own_transcript is not None and transcript != own_transcript.resolve():
        print(
            f"spawn_ledger.py: refusing --reconcile-transcript {raw_transcript}: "
            f"it is not this seat's own transcript ({own_transcript})",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    try:
        appended, total, skipped = reconcile_spawns(scratch, transcript)
    except (LedgerRefusal, OSError) as refusal:
        print(f"spawn_ledger.py: {refusal}", file=sys.stderr)
        return EXIT_REFUSED
    print(
        f"spawn_ledger.py: reconcile appended={appended} spawns={total} "
        f"skipped_lines={skipped}",
        file=sys.stderr,
    )
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="spawn_ledger.py",
        description=(
            "Record the launching seat's own context size and turn count in "
            "<scratch>/context.tsv, and emit a STOP-AND-HAND-OFF line when the "
            "recorded peak crosses the selected model's STOP limit."
        ),
    )
    parser.add_argument(
        "--scratch",
        type=Path,
        required=True,
        help="Sitting scratch dir; the ledger is <scratch>/context.tsv",
    )
    # No fixed choices: the secondary value comes from the engine adapter,
    # which is never called to build the parser. resolve_context_rails below
    # validates the value before any read or write.
    parser.add_argument(
        "--harness",
        default=None,
        help="Transcript harness to read (default: secondary)",
    )
    parser.add_argument(
        "--seat-id",
        default=None,
        help=(
            "Launching seat UUID. When omitted, read field 2 of "
            "<scratch>/watcher.ready; cwd is never an identity source"
        ),
    )
    parser.add_argument(
        "--session-id",
        default=None,
        help="Parent UUID fallback used only with --spawn-line",
    )
    parser.add_argument(
        "--model",
        default=None,
        metavar="PINNED_ID",
        help=(
            "Pinned model id for the selected harness. Claude accepts "
            "claude-* ids with an optional [1m] suffix. A secondary id accepts "
            "provider/model selectors and resolves their context window from "
            "the catalog. LAUNCH_SEAT_STOP_TOKENS overrides the resolved limit."
        ),
    )
    parser.add_argument(
        "--kind",
        choices=SUPPORTED_KINDS,
        default="continuation",
        help="Work kind; self-contained kinds record context without directives",
    )
    parser.add_argument(
        "--wrap-tokens",
        type=int,
        default=None,
        help="Per-launch WRAP threshold; STOP is WRAP plus 60000",
    )
    parser.add_argument(
        "--no-directives",
        action="store_true",
        help=(
            "Record context without directives or growth warnings, while the "
            "work kind stays as given (a design seat's watch)"
        ),
    )
    parser.add_argument(
        "--session",
        type=Path,
        default=None,
        help=(
            "The launching seat's own secondary session JSONL under "
            "<sessions root>/<cwd>/. Optional: by default the helper "
            "identifies the caller's own session itself and refuses one that "
            "is not it"
        ),
    )
    parser.add_argument(
        "--label",
        default="-",
        help="Free text naming this launch (row, model, kind); whitespace is collapsed",
    )
    parser.add_argument(
        "--allow-path",
        action="store_true",
        help="Accept a --session path outside the sessions root (fixtures, tests)",
    )
    parser.add_argument(
        "--spawn-line",
        default=None,
        metavar="LINE",
        help=(
            "Append LINE to <scratch>/spawns.tsv as one atomic, flock-guarded "
            "write, instead of a by-hand `printf ... >> spawns.tsv` in the "
            "seat's own shell (the #358 launch-line "
            "interleave). When given this is the ONLY action taken: "
            "--session/--label/--allow-path are ignored and no context.tsv "
            "line is written. An embedded newline in LINE is collapsed to a "
            "space; tabs (the caller's own fields) are kept."
        ),
    )
    parser.add_argument(
        "--parent-session",
        default=None,
        metavar="UUID",
        help=(
            "With --spawn-line: the calling seat's own session id, written as "
            "a trailing parent=<uuid> field. Default: CLAUDE_SESSION_ID, then "
            "CLAUDE_CODE_SESSION_ID, then --session-id, else parent=unknown; a malformed "
            "--parent-session is refused, malformed environment values are skipped."
        ),
    )
    parser.add_argument(
        "--reconcile-transcript",
        type=Path,
        default=None,
        metavar="SESSION_JSONL",
        help=(
            "Before anything else, append a spawns.tsv row for every Agent-tool "
            "call in this Claude transcript that has none yet (see the module "
            "docstring). The launch check then runs as usual."
        ),
    )
    parser.add_argument(
        "--reconcile-only",
        action="store_true",
        help="With --reconcile-transcript: stop after the reconcile",
    )
    args = parser.parse_args(argv)
    if args.reconcile_only and args.reconcile_transcript is None:
        parser.error("--reconcile-only requires --reconcile-transcript")
    # Omitted --harness retains the legacy split: OMP transcript reading below,
    # but the original Claude/default model-limit policy. A given value, the
    # empty string included, is validated as given and never read as omitted.
    rails_harness = "claude" if args.harness is None else args.harness
    try:
        rails = resolve_context_rails(
            args.model,
            harness=rails_harness,
            kind=args.kind,
            wrap_tokens=args.wrap_tokens,
        )
    except ValueError as exc:
        parser.error(str(exc))
    if args.no_directives:
        rails = ContextRails(None, None)
    limit = rails.stop_tokens or resolve_context_limit(
        args.model, harness=rails_harness
    )
    diet_limit = (
        max(DIET_WARN_LIMIT, rails.wrap_tokens - 40_000)
        if rails.wrap_tokens is not None
        else DIET_WARN_LIMIT
    )

    if args.spawn_line is not None:
        try:
            spawn_parent = resolve_parent_session(args.parent_session, args.session_id)
        except LedgerRefusal as refusal:
            print(f"spawn_ledger.py: {refusal}", file=sys.stderr)
            return EXIT_REFUSED
        return _run_spawn_line(args.scratch, args.spawn_line, spawn_parent)

    # Resolve each path input exactly once, strictly (CM9's D1/D3), and reuse
    # that same resolved object for every subsequent check and read.
    try:
        scratch = args.scratch.expanduser().resolve(strict=True)
    except OSError:
        print(
            f"spawn_ledger.py: no such scratch dir: {args.scratch}",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    if not scratch.is_dir():
        print(
            f"spawn_ledger.py: scratch is not a directory: {args.scratch}",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    try:
        check_scratch_dir(scratch)
    except LedgerRefusal as refusal:
        print(f"spawn_ledger.py: {refusal}", file=sys.stderr)
        return EXIT_REFUSED

    seat_id: str | None = None
    if args.seat_id is not None or (
        not args.reconcile_only
        and (args.harness == "claude" or args.session is None)
    ):
        try:
            seat_id = resolve_seat_id(args.seat_id, scratch)
        except LedgerRefusal as refusal:
            print(f"spawn_ledger.py: {refusal}", file=sys.stderr)
            return EXIT_REFUSED

    claude_check = args.harness == "claude" and not args.reconcile_only
    if args.reconcile_transcript is not None and not claude_check:
        status = _run_reconcile(scratch, args.reconcile_transcript)
        if status != EXIT_OK or args.reconcile_only:
            return status

    if args.harness == "claude":
        assert seat_id is not None
        return _run_claude(
            explicit_reconcile=args.reconcile_transcript,
            scratch=scratch,
            label=args.label,
            seat_id=seat_id,
            limit=limit,
            diet_limit=diet_limit,
            directives=rails.stop_tokens is not None,
            growth=not args.no_directives,
            kind=args.kind,
        )

    if seat_id is not None and not args.allow_path:
        session = resolve_omp_transcript(seat_id)
        if session is None:
            return EXIT_REFUSED
        if args.session is not None:
            try:
                named_session = args.session.expanduser().resolve(strict=True)
            except OSError:
                print(f"spawn_ledger.py: no such file: {args.session}", file=sys.stderr)
                return EXIT_MISSING
            if named_session != session:
                print(
                    "spawn_ledger.py: --seat-id and --session name different "
                    "seats (spawn_ledger_seat_id_session_conflict)",
                    file=sys.stderr,
                )
                return EXIT_REFUSED
        bound = BOUND_MATCH
    else:
        # An explicitly named transcript keeps its existing ownership check.
        # Default identity resolution never reaches this branch: it is bound
        # to --seat-id or watcher.ready before transcript selection.
        try:
            own = None if args.allow_path else resolve_own_session(Path.cwd())
        except (OSError, ValueError, LedgerRefusal) as exc:
            print(f"spawn_ledger.py: could not identify this seat's own session: {exc}", file=sys.stderr)
            return EXIT_REFUSED

        if args.session is None:
            if own is None:
                print(
                    "spawn_ledger.py: could not identify this seat's own session "
                    f"under {_sessions_root()} for cwd {Path.cwd()}; run the helper "
                    "from the seat's own cwd, or pass --session explicitly",
                    file=sys.stderr,
                )
                return EXIT_REFUSED
            session, bound = own, BOUND_SELF
        else:
            try:
                session = args.session.expanduser().resolve(strict=True)
            except OSError:
                print(f"spawn_ledger.py: no such file: {args.session}", file=sys.stderr)
                return EXIT_MISSING
            try:
                contained = args.allow_path or _is_under_sessions(session)
            except (OSError, ValueError) as exc:
                print(f"spawn_ledger.py: {exc}", file=sys.stderr)
                return EXIT_REFUSED
            if not contained:
                print(
                    f"spawn_ledger.py: refusing path not under "
                    f"{_sessions_root()}: {args.session}",
                    file=sys.stderr,
                )
                return EXIT_REFUSED
            if not session.is_file():
                print(f"spawn_ledger.py: no such file: {args.session}", file=sys.stderr)
                return EXIT_MISSING
            if own is not None and own != session:
                print(
                    f"spawn_ledger.py: refusing {args.session}: it is not this "
                    f"seat's own session (this cwd's live session is {own.name}). "
                    "Omit --session and the helper will find it.",
                    file=sys.stderr,
                )
                return EXIT_REFUSED
            bound = BOUND_MATCH if own is not None else BOUND_UNVERIFIED

        if bound == BOUND_UNVERIFIED:
            print(
                "spawn_ledger.py: WARNING: could not verify that this transcript "
                "is the caller's own session, so the reading is recorded "
                "bound=unverified — close_records_rail.py will refuse to certify "
                "a close from this ledger.",
                file=sys.stderr,
            )

    try:
        reading = read_context(session)
    except LedgerRefusal as refusal:
        print(f"spawn_ledger.py: {refusal}", file=sys.stderr)
        return EXIT_REFUSED
    try:
        lines = record_context(
            scratch,
            reading,
            label=args.label,
            session_name=session.name,
            bound=bound,
            limit=limit,
            diet_limit=diet_limit,
            directives=rails.stop_tokens is not None,
            growth=not args.no_directives,
            kind=args.kind,
        )
    except LedgerRefusal as refusal:
        print(f"spawn_ledger.py: {refusal}", file=sys.stderr)
        return EXIT_REFUSED
    for line in lines:
        print(line)
    return (
        EXIT_CROSSED
        if rails.stop_tokens is not None and reading.peak_tokens > limit
        else EXIT_OK
    )


if __name__ == "__main__":
    sys.exit(main())
